//! Exact query lexer, recursive-descent parser, tree renderer, and `explain` builder
//! matching `scripts/session-index-backend.py` (cass-compatible lexical syntax).

use serde::Serialize;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Token {
    LParen,
    RParen,
    Op(OpKind),
    Phrase(Vec<String>),
    Run(String),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OpKind {
    And,
    Or,
    Not,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Expr {
    Term(String),
    Wildcard(String),
    Phrase(Vec<String>),
    Not(Box<Expr>),
    And(Vec<Expr>),
    Or(Vec<Expr>),
}

#[derive(Debug, Default)]
pub struct ParseInfo {
    pub ops: Vec<&'static str>,
    pub implicit: bool,
}

impl ParseInfo {
    fn note(&mut self, op: &'static str) {
        if !self.ops.contains(&op) {
            self.ops.push(op);
        }
    }
}

/// Tokenize text identically to Python's `re.compile(r"[^\W_]+").findall(s.lower())`.
pub fn tokenize_alnum(s: &str) -> Vec<String> {
    let lower = s.to_lowercase();
    let mut out = Vec::new();
    let mut start: Option<usize> = None;
    for (idx, ch) in lower.char_indices() {
        if ch.is_alphanumeric() {
            if start.is_none() {
                start = Some(idx);
            }
        } else if let Some(st) = start.take() {
            out.push(lower[st..idx].to_string());
        }
    }
    if let Some(st) = start {
        out.push(lower[st..].to_string());
    }
    out
}

/// Split a `run` token into word/wildcard pieces matching Python's `WORDRX = r"(?:[^\W_]|\*)+"`.
fn split_word_or_wild(s: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut start: Option<usize> = None;
    for (idx, ch) in s.char_indices() {
        if ch.is_alphanumeric() || ch == '*' {
            if start.is_none() {
                start = Some(idx);
            }
        } else if let Some(st) = start.take() {
            out.push(s[st..idx].to_string());
        }
    }
    if let Some(st) = start {
        out.push(s[st..].to_string());
    }
    out
}

/// Lex query identically to `session-index-backend.py:lex_query`.
pub fn lex_query(q: &str, upper_ops_only: bool) -> (Vec<Token>, bool) {
    let chars: Vec<(usize, char)> = q.char_indices().collect();
    let n = chars.len();
    let mut toks = Vec::new();
    let mut syntax = false;
    let mut i = 0;

    while i < n {
        let (byte_i, c) = chars[i];
        if c.is_whitespace() {
            i += 1;
        } else if c == '(' {
            toks.push(Token::LParen);
            i += 1;
        } else if c == ')' {
            toks.push(Token::RParen);
            i += 1;
        } else if c == '"' {
            let start_byte = byte_i + c.len_utf8();
            let mut j = i + 1;
            while j < n && chars[j].1 != '"' {
                j += 1;
            }
            let end_byte = if j < n { chars[j].0 } else { q.len() };
            toks.push(Token::Phrase(tokenize_alnum(&q[start_byte..end_byte])));
            i = if j < n { j + 1 } else { n };
        } else if c == '-'
            && (i == 0 || chars[i - 1].1.is_whitespace() || chars[i - 1].1 == '(')
            && i + 1 < n
            && (matches!(chars[i + 1].1, '"' | '(' | '*') || chars[i + 1].1.is_alphanumeric())
        {
            toks.push(Token::Op(OpKind::Not));
            syntax = true;
            i += 1;
        } else {
            let start_byte = byte_i;
            let mut j = i;
            while j < n && !chars[j].1.is_whitespace() && !matches!(chars[j].1, '"' | '(' | ')') {
                j += 1;
            }
            let end_byte = if j < n { chars[j].0 } else { q.len() };
            let run = &q[start_byte..end_byte];
            i = j;
            let lower = run.to_lowercase();
            let is_op = matches!(run, "AND" | "OR" | "NOT")
                || (!upper_ops_only && matches!(lower.as_str(), "and" | "or" | "not"));
            if is_op {
                let kind = match lower.as_str() {
                    "and" => OpKind::And,
                    "or" => OpKind::Or,
                    _ => OpKind::Not,
                };
                toks.push(Token::Op(kind));
                syntax = true;
            } else {
                if run.contains('*') {
                    syntax = true;
                }
                toks.push(Token::Run(lower));
            }
        }
    }
    (toks, syntax)
}

fn flatten_kind(is_and: bool, items: Vec<Option<Expr>>) -> Option<Expr> {
    let mut flat = Vec::new();
    for item in items.into_iter().flatten() {
        match (is_and, item) {
            (true, Expr::And(v)) => flat.extend(v),
            (false, Expr::Or(v)) => flat.extend(v),
            (_, other) => flat.push(other),
        }
    }
    match flat.len() {
        0 => None,
        1 => Some(flat.pop().unwrap()),
        _ => Some(if is_and {
            Expr::And(flat)
        } else {
            Expr::Or(flat)
        }),
    }
}

struct Parser<'a> {
    toks: &'a [Token],
    pos: usize,
    info: ParseInfo,
}

impl<'a> Parser<'a> {
    fn peek(&self) -> Option<&'a Token> {
        self.toks.get(self.pos)
    }

    fn is_op(&self, kind: OpKind) -> bool {
        matches!(self.peek(), Some(Token::Op(k)) if *k == kind)
    }

    fn p_or(&mut self) -> Option<Expr> {
        let mut parts = vec![self.p_and()];
        while self.is_op(OpKind::Or) {
            self.pos += 1;
            self.info.note("OR");
            parts.push(self.p_and());
        }
        flatten_kind(false, parts)
    }

    fn p_and(&mut self) -> Option<Expr> {
        let mut items: Vec<Option<Expr>> = Vec::new();
        let mut explicit = false;
        loop {
            match self.peek() {
                None | Some(Token::RParen) | Some(Token::Op(OpKind::Or)) => break,
                Some(Token::Op(OpKind::And)) => {
                    self.pos += 1;
                    self.info.note("AND");
                    explicit = true;
                }
                _ => {
                    if !items.is_empty() && !explicit {
                        self.info.implicit = true;
                    }
                    explicit = false;
                    items.push(self.p_unary());
                }
            }
        }
        flatten_kind(true, items)
    }

    fn p_unary(&mut self) -> Option<Expr> {
        if self.is_op(OpKind::Not) {
            self.pos += 1;
            self.info.note("NOT");
            return self.p_unary().map(|x| Expr::Not(Box::new(x)));
        }
        self.p_atom()
    }

    fn p_atom(&mut self) -> Option<Expr> {
        let t = self.peek()?;
        if matches!(t, Token::RParen | Token::Op(_)) {
            return None;
        }
        self.pos += 1;
        match t {
            Token::LParen => {
                let x = self.p_or();
                if matches!(self.peek(), Some(Token::RParen)) {
                    self.pos += 1;
                }
                x
            }
            Token::Phrase(words) => match words.len() {
                0 => None,
                1 => Some(Expr::Term(words[0].clone())),
                _ => Some(Expr::Phrase(words.clone())),
            },
            Token::Run(run) => {
                let mut parts = Vec::new();
                for piece in split_word_or_wild(run) {
                    if piece.contains('*') {
                        if !piece.trim_matches('*').is_empty() {
                            parts.push(Some(Expr::Wildcard(piece)));
                        }
                    } else {
                        parts.push(Some(Expr::Term(piece)));
                    }
                }
                flatten_kind(true, parts)
            }
            Token::RParen | Token::Op(_) => None,
        }
    }
}

pub fn parse_query(toks: &[Token]) -> (Option<Expr>, ParseInfo) {
    let mut p = Parser {
        toks,
        pos: 0,
        info: ParseInfo::default(),
    };
    let mut out = Vec::new();
    while p.pos < p.toks.len() {
        out.push(p.p_or());
        if matches!(p.peek(), Some(Token::RParen)) {
            p.pos += 1;
        }
    }
    (flatten_kind(true, out), p.info)
}

pub fn render_tree(x: &Expr) -> String {
    match x {
        Expr::Term(w) | Expr::Wildcard(w) => w.clone(),
        Expr::Phrase(ws) => format!("\"{}\"", ws.join(" ")),
        Expr::Not(inner) => {
            let r = render_tree(inner);
            match inner.as_ref() {
                Expr::And(_) | Expr::Or(_) => format!("NOT ({r})"),
                _ => format!("NOT {r}"),
            }
        }
        Expr::And(children) => children
            .iter()
            .map(|c| match c {
                Expr::Or(_) => format!("({})", render_tree(c)),
                _ => render_tree(c),
            })
            .collect::<Vec<_>>()
            .join(" AND "),
        Expr::Or(children) => children
            .iter()
            .map(|c| match c {
                Expr::And(_) => format!("({})", render_tree(c)),
                _ => render_tree(c),
            })
            .collect::<Vec<_>>()
            .join(" OR "),
    }
}

pub fn wild_kind(pat: &str) -> &'static str {
    let lead = pat.starts_with('*');
    let trail = pat.ends_with('*');
    let mid = pat.trim_matches('*').contains('*');
    if mid {
        "complex (*)"
    } else if lead && trail {
        "substring (*)"
    } else if lead {
        "suffix (*)"
    } else {
        "prefix (*)"
    }
}

#[derive(Serialize)]
pub struct ExplainSubterm {
    pub text: String,
    pub pattern: &'static str,
}

#[derive(Serialize)]
pub struct ExplainTerm {
    pub text: String,
    pub negated: bool,
    pub subterms: Vec<ExplainSubterm>,
}

#[derive(Serialize)]
pub struct ExplainParsed {
    pub terms: Vec<ExplainTerm>,
    pub phrases: Vec<String>,
    pub operators: Vec<&'static str>,
    pub implicit_and: bool,
    pub structure: String,
}

#[derive(Serialize)]
pub struct ExplainOutput {
    pub original_query: String,
    pub parsed: ExplainParsed,
    pub query_type: &'static str,
    pub index_strategy: &'static str,
    pub wildcard_applied: bool,
    pub estimated_cost: &'static str,
    pub warnings: Vec<&'static str>,
}

fn walk_explain(x: &Expr, neg: bool, terms: &mut Vec<ExplainTerm>, phrases: &mut Vec<String>) {
    match x {
        Expr::Term(w) => terms.push(ExplainTerm {
            text: w.clone(),
            negated: neg,
            subterms: vec![ExplainSubterm {
                text: w.clone(),
                pattern: "exact",
            }],
        }),
        Expr::Wildcard(pat) => terms.push(ExplainTerm {
            text: pat.clone(),
            negated: neg,
            subterms: vec![ExplainSubterm {
                text: pat.clone(),
                pattern: wild_kind(pat),
            }],
        }),
        Expr::Phrase(ws) => phrases.push(ws.join(" ")),
        Expr::Not(inner) => walk_explain(inner, !neg, terms, phrases),
        Expr::And(children) | Expr::Or(children) => {
            for c in children {
                walk_explain(c, neg, terms, phrases);
            }
        }
    }
}

pub fn explain_query(q: &str, upper_ops_only: bool) -> ExplainOutput {
    let (toks, _) = lex_query(q, upper_ops_only);
    let (tree, info) = parse_query(&toks);
    let mut terms = Vec::new();
    let mut phrases = Vec::new();
    if let Some(ref t) = tree {
        walk_explain(t, false, &mut terms, &mut phrases);
    }
    let wilds: Vec<&'static str> = terms
        .iter()
        .map(|t| t.subterms[0].pattern)
        .filter(|p| *p != "exact")
        .collect();
    let n_items = terms.len() + phrases.len();
    let query_type = if !wilds.is_empty() {
        "wildcard"
    } else if !info.ops.is_empty() {
        "boolean"
    } else {
        "simple"
    };
    let leading = wilds
        .iter()
        .any(|k| k.starts_with("suffix") || k.starts_with("substring"));
    let index_strategy = if n_items > 1 || !info.ops.is_empty() {
        "boolean_combination"
    } else if leading {
        "regex_scan"
    } else {
        "edge_ngram"
    };
    let mut warnings = Vec::new();
    if leading {
        warnings.push("Leading wildcards (*foo) require regex scan and may be slow on large indexes");
    }
    let estimated_cost = if leading {
        "high"
    } else if info.ops.contains(&"OR") || n_items > 2 || !wilds.is_empty() {
        "medium"
    } else {
        "low"
    };
    ExplainOutput {
        original_query: q.to_string(),
        parsed: ExplainParsed {
            terms,
            phrases,
            operators: info.ops,
            implicit_and: info.implicit,
            structure: tree.as_ref().map(render_tree).unwrap_or_default(),
        },
        query_type,
        index_strategy,
        wildcard_applied: false,
        estimated_cost,
        warnings,
    }
}

/// Match a lowercase wildcard pattern (where `*` matches zero or more chars) against `text`.
pub fn glob_matches(pattern: &str, text: &str) -> bool {
    CompiledGlob::new(pattern).matches_bytes(text.as_bytes())
}

/// Pre-compiled byte-level wildcard matcher (`*` matches zero or more UTF-8 bytes)
/// using SIMD `memchr::memmem::Finder` with zero per-key heap allocations.
pub struct CompiledGlob<'a> {
    exact: Option<&'a [u8]>,
    prefix: &'a [u8],
    suffix: &'a [u8],
    mids: Vec<memchr::memmem::Finder<'a>>,
    min_len: usize,
}

impl<'a> CompiledGlob<'a> {
    pub fn new(pattern: &'a str) -> Self {
        if !pattern.contains('*') {
            let b = pattern.as_bytes();
            return Self {
                exact: Some(b),
                prefix: b,
                suffix: &[],
                mids: Vec::new(),
                min_len: b.len(),
            };
        }
        let parts: Vec<&'a str> = pattern.split('*').collect();
        let prefix = parts[0].as_bytes();
        let suffix = parts[parts.len() - 1].as_bytes();
        let mut mids = Vec::new();
        let mut min_len = prefix.len() + suffix.len();
        for &mid in &parts[1..parts.len() - 1] {
            if !mid.is_empty() {
                let mb = mid.as_bytes();
                min_len += mb.len();
                mids.push(memchr::memmem::Finder::new(mb));
            }
        }
        Self {
            exact: None,
            prefix,
            suffix,
            mids,
            min_len,
        }
    }

    #[inline]
    pub fn prefix(&self) -> &'a [u8] {
        self.prefix
    }

    #[inline]
    pub fn is_pure_prefix(&self) -> bool {
        self.exact.is_none()
            && !self.prefix.is_empty()
            && self.suffix.is_empty()
            && self.mids.is_empty()
    }

    #[inline]
    pub fn matches_bytes(&self, text: &[u8]) -> bool {
        if let Some(ex) = self.exact {
            return text == ex;
        }
        if text.len() < self.min_len {
            return false;
        }
        let mut rest = text;
        if !self.prefix.is_empty() {
            match rest.strip_prefix(self.prefix) {
                Some(r) => rest = r,
                None => return false,
            }
        }
        if !self.suffix.is_empty() {
            match rest.strip_suffix(self.suffix) {
                Some(r) => rest = r,
                None => return false,
            }
        }
        for finder in &self.mids {
            match finder.find(rest) {
                Some(pos) => rest = &rest[pos + finder.needle().len()..],
                None => return false,
            }
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lex_and_parse_basic_boolean() {
        let (toks, syn) = lex_query("foo -bar (baz OR \"hello world\")", true);
        assert!(syn);
        let (tree, info) = parse_query(&toks);
        assert_eq!(
            render_tree(&tree.unwrap()),
            "foo AND NOT bar AND (baz OR \"hello world\")"
        );
        assert!(info.ops.contains(&"NOT"));
        assert!(info.ops.contains(&"OR"));
        assert!(info.implicit);
    }

    #[test]
    fn lowercase_ops_stay_terms_when_upper_only() {
        let (toks, syn) = lex_query("cat and dog or bird", true);
        assert!(!syn);
        let (tree, info) = parse_query(&toks);
        assert!(info.ops.is_empty());
        assert_eq!(render_tree(&tree.unwrap()), "cat AND and AND dog AND or AND bird");
    }

    #[test]
    fn hyphenated_word_splits_without_negation() {
        let (toks, syn) = lex_query("claude-transcript-hold", true);
        assert!(!syn);
        let (tree, _) = parse_query(&toks);
        assert_eq!(
            render_tree(&tree.unwrap()),
            "claude AND transcript AND hold"
        );
    }

    #[test]
    fn glob_matching() {
        assert!(glob_matches("auth*", "authentication"));
        assert!(!glob_matches("auth*", "oauth"));
        assert!(glob_matches("*auth", "oauth"));
        assert!(glob_matches("*mid*", "xmidy"));
        assert!(glob_matches("a*b*c", "axxxbyyyc"));
        assert!(!glob_matches("a*b*c", "axxxbyyyd"));
        let cg = CompiledGlob::new("tant*vy");
        assert_eq!(cg.prefix(), b"tant");
        assert!(!cg.is_pure_prefix());
        assert!(cg.matches_bytes(b"tantivy"));
        assert!(cg.matches_bytes(b"tant_mid_vy"));
        assert!(!cg.matches_bytes(b"tantiv"));
        assert!(CompiledGlob::new("tant*").is_pure_prefix());
        assert!(CompiledGlob::new("*café*").matches_bytes("mycafébar".as_bytes()));
    }
}
