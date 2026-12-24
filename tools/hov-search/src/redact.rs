//! Linear-time O(N) credential redaction matching `bin/papercut.py` REDACTIONS and
//! `scripts/session-search.py` EXTRA_REDACTIONS. Uses Rust's finite-automaton `regex`
//! engine, which guarantees linear time with zero catastrophic backtracking.

use std::borrow::Cow;
use std::sync::OnceLock;

use regex::bytes::RegexSet as ByteRegexSet;
use regex::{Captures, Regex};

/// papercut's `_EDGE`: where a token may begin. `\b` alone misses one that follows an
/// encoded separator, such as the literal `\n` of JSON text, whose `n` is a word character.
macro_rules! edge {
    () => {
        concat!(
            r"(?-u:\b|\\[bfnrtv0]|\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|%[0-7][0-9a-fA-F]",
            r"|(?:\x1b|\\(?:u001[bB]|x1[bB]|033|e))\[[0-9;]*[A-Za-z])"
        )
    };
}

/// papercut's `_SEP`: a separator inside a value, which takes the value after it too.
macro_rules! sep {
    () => {
        concat!(
            r"(?-u:(?:\\*[\x22'])?\s*[:=]\s*(?:\\*[\x22'])?",
            r"(?:(?:basic|bearer|token|apikey|bot|key)\s+)?)"
        )
    };
}

const KB_TAIL: &str = concat!("PRIV", "ATE KEY-----");
const PREFIXES: &str =
    r"sk-|gh[pousr]_|github_pat_|xox[abprs]-|AKIA|ASIA|glpat-|[spr]k_(?:live|test)_|AIza";
const NAME_PAT: &str =
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)";

const BEARER_PAT: &str = concat!(r"(?i-u)(", edge!(), r"bearer\s+)[\w./+=-]{12,}");
const AUTH_PAT: &str = concat!(
    r"(?i)(",
    edge!(),
    r"authorization(?:\\?[\x22'])?(?-u:\s)*[:=](?-u:\s)*(?:\\?[\x22'])?",
    r"(?:(?:basic|bearer|token|apikey|bot|key)(?-u:\s)+)?)(?:",
    sep!(),
    r"|[^\s\\]|\\+)+"
);
const TOK_PAT: &str = concat!(
    r"(?-u)(",
    edge!(),
    r"(?:sk-|ghp_|gho_|ghu_|ghs_|ghr_|github_pat_|xox[abprs]-|AKIA|glpat-))[\w-]{8,}"
);
const STRIPE_PAT: &str = concat!(r"(?-u)(", edge!(), r"(?:sk|pk|rk)_(?:live|test)_)\w{8,}");
const GOOGLE_PAT: &str = concat!(r"(?-u)(", edge!(), r"AIza)[\w-]{20,}");
const AWS_PAT: &str = concat!(r"(?-u)(", edge!(), r"ASIA)[0-9A-Z]{16}\b");
const JWT_PAT: &str = concat!(r"(?-u)(", edge!(), r"eyJ[\w-]{6,})\.[\w-]{6,}\.[\w-]{6,}\b");
const URL_PAT: &str = r"((?-u:[\w+.-]))://([^\s:@/]+):([^\s@/]+)@";
const URL_TAIL_PAT: &str = r"(://[^\s:@/]+:)([^\s@/]+)\z";
/// Vendors papercut's table does not name: xAI, Groq, Hugging Face, npm, Supabase, PostHog,
/// Stripe webhooks, Replicate, Firecrawl, Vercel, Resend.
macro_rules! vendors {
    () => {
        r"(?:xai-|gsk_|hf_|npm_|sbp_|phx_|whsec_|r8_|fc-|vcp_|re_[A-Za-z0-9]{6,12}_)"
    };
}
const VENDOR_TRIGGER: &str = concat!(vendors!(), r"[A-Za-z0-9]{20}");
/// A Discord bot's token, a Google OAuth client secret, a Tailscale key, a Supabase secret key
/// (its body holds `_` and `-`, which the vendor rule's does not).
macro_rules! other_tokens {
    () => {
        r"(?:[MNO][\w-]{23,27}\.[\w-]{6}\.[\w-]{7}|GOCSPX-|tskey-[a-z]+-|sb_secret_)[\w-]{20}"
    };
}
const VENDOR_PAT: &str = concat!(r"(?-u)(", edge!(), vendors!(), r")[A-Za-z0-9]{20,}");
const OTHER_PAT: &str = concat!(r"(?-u)(", edge!(), r")", other_tokens!(), r"[\w-]*");
const WEBHOOK_PAT: &str = r"(?-u)(discord(?:app)?\.com/api/webhooks/\d+/)[\w-]{20,}";

/// A password someone typed in plain words, where the named rule does not reach: "sudo pw is
/// x", "**password:** x", "use x as the password". The value holds a digit or one of
/// `@#$%^&`, so "the password is required" stays readable, and a password made only of
/// letters stays visible. The same pattern text, piece by piece, is in
/// `scripts/session-search.py`; blanks are spelled out because `\s` differs there.
const PW: &str = r"(?i-u:\b(?:pw|pwd|passwd|password|passcode|passphrase)s?\b)";
const PW_GAP: &str = r"[ \t\r\n\xa0]{1,3}";
const PW_CHAR: &str = r"[^ \t\r\n\xa0\x22`]";
const PW_MARK: &str = r"[0-9@#$%^&]";

/// Right after the word, further on, before it.
fn pw_pats() -> [String; 3] {
    let value = format!(
        r"[\x22'`*_\\(\[]{{0,4}})(?:{PW_CHAR}{{3,64}}{PW_MARK}{PW_CHAR}*|{PW_CHAR}{{2}}{PW_MARK}{PW_CHAR}+|{PW_CHAR}{PW_MARK}{PW_CHAR}{{2,}}|{PW_MARK}{PW_CHAR}{{3,}})"
    );
    [
        format!("({PW}{PW_GAP}{value}"),
        format!(
            concat!(
                r"({PW}[^\n]{{0,60}}?(?:[:=>\u2192]\**[ \t\r\n\xa0]{{0,3}}|[|,\u2013\u2014-]{PW_GAP}",
                r"|(?:['\u2019]s|[ \t\r\n\xa0](?i-u:is|was|are|be|to|and|or)){PW_GAP})",
                r"(?:(?:(?i-u:now|still|just|always|currently|maybe|probably|actually|literally|only)|(?i-u:it)['\u2019]?(?i-u:s))",
                r"{PW_GAP}){{0,2}}{value}"
            ),
            PW = PW,
            PW_GAP = PW_GAP,
            value = value
        ),
        format!(
            concat!(
                r"(\A|[ \t\r\n\xa0])([^ \t\r\n\xa0]{{4,64}})({PW_GAP}(?i-u:is|was|as|for){PW_GAP}",
                r"(?:[A-Za-z'\u2019-]{{1,12}}{PW_GAP}){{0,4}}{PW}(?:[ \t\r\n\xa0.,;:!?)\x22'`*|]|\z))"
            ),
            PW = PW,
            PW_GAP = PW_GAP
        ),
    ]
}

fn kb_full_pat() -> String {
    format!(r"(?s)(-----BEGIN [A-Z ]*{KB_TAIL}).*?(-----END [A-Z ]*{KB_TAIL})")
}
fn kb_open_pat() -> String {
    format!(r"-----BEGIN [A-Z ]*{KB_TAIL}")
}
fn pref_tail_pat() -> String {
    format!(r"(?-u)({edge}(?:{PREFIXES}))[\w-]{{1,7}}\z", edge = edge!())
}
fn named_pat() -> String {
    format!(
        r"(?i)({NAME_PAT})((?:\\*[\x22'])?(?-u:\s)*[:=](?-u:\s)*(?:\\*[\x22'])?)(?:(?:{sep}|[^\s\x22'\\,;&)]|\\+[^\s\x22'\\,;&)]){{4,}}|[^\s\x22',;&)]{{4,}})",
        sep = sep!()
    )
}
fn named_esc_pat() -> String {
    format!(
        r"(?i)({NAME_PAT}(?:\\[\x22'](?-u:\s)*[:=](?-u:\s)*(?:\\[\x22'])?|(?-u:\s)*[:=](?-u:\s)*\\[\x22']))[^\s\x22'\\,;&)]{{4,}}"
    )
}

fn trigger_re() -> &'static regex::bytes::Regex {
    static TRIGGER: OnceLock<regex::bytes::Regex> = OnceLock::new();
    TRIGGER.get_or_init(|| {
        // No edge before the prefixes: the rules decide where a token may begin.
        let trigger_pat = format!(
            r"(?-u){KB_TAIL}|://[^\s:@/]+:[^\s@/]+(?:@|\z)|webhooks/[0-9]|{PREFIXES}|{VENDOR_TRIGGER}|{other}|eyJ|(?i:bearer\s|authorization(?:\\?[\x22'])?\s*[:=]|{NAME_PAT}(?:\\*[\x22'])?\s*[:=])|{PW}",
            other = other_tokens!()
        );
        regex::bytes::Regex::new(&trigger_pat).expect("valid trigger regex")
    })
}

fn rule_set() -> &'static ByteRegexSet {
    static SET: OnceLock<ByteRegexSet> = OnceLock::new();
    SET.get_or_init(|| {
        let kb_full = format!(r"(?s-u)-----BEGIN [A-Z ]*{KB_TAIL}.*?-----END [A-Z ]*{KB_TAIL}");
        let kb_open = format!(r"(?s-u)-----BEGIN [A-Z ]*{KB_TAIL}[\s\S]+\z");
        let pref_tail = pref_tail_pat();
        let named = format!(
            r"(?i-u){NAME_PAT}(?:\\*[\x22'])?\s*[:=]\s*(?:\\*[\x22'])?(?:{sep}|[^\s\x22',;&)]){{4,}}",
            sep = sep!()
        );
        let named_esc = format!(
            r"(?i-u){NAME_PAT}(?:\\[\x22']\s*[:=]\s*(?:\\[\x22'])?|\s*[:=]\s*\\[\x22'])[^\s\x22'\\,;&)]{{4,}}"
        );
        ByteRegexSet::new([
            kb_full.as_str(),
            BEARER_PAT,
            concat!(
                r"(?i-u)",
                edge!(),
                r"authorization(?:\\?[\x22'])?\s*[:=]\s*\S+"
            ),
            TOK_PAT,
            STRIPE_PAT,
            GOOGLE_PAT,
            JWT_PAT,
            r"(?-u)[\w+.-]://[^\s:@/]+:[^\s@/]+@",
            named.as_str(),
            kb_open.as_str(),
            pref_tail.as_str(),
            r"(?-u)://[^\s:@/]+:[^\s@/]+\z",
            AWS_PAT,
            WEBHOOK_PAT,
            named_esc.as_str(),
            VENDOR_PAT,
            OTHER_PAT,
            // Which of the three spoken-password rules applies is left to them.
            PW,
        ])
        .expect("valid redaction RegexSet")
    })
}

// Per-rule lazy compilation: a CLI invocation that hits only one secret class compiles
// only that single ASCII-mode `(?-u)` Regex instead of all 15.
fn re_kb_full() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(&kb_full_pat()).expect("valid key_block_full regex"))
}
fn re_bearer() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(BEARER_PAT).expect("valid bearer regex"))
}
fn re_auth() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(AUTH_PAT).expect("valid authorization regex"))
}
fn re_tok() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(TOK_PAT).expect("valid token_prefix regex"))
}
fn re_stripe() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(STRIPE_PAT).expect("valid stripe_key regex"))
}
fn re_google() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(GOOGLE_PAT).expect("valid google_key regex"))
}
fn re_jwt() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(JWT_PAT).expect("valid jwt regex"))
}
fn re_url() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(URL_PAT).expect("valid url_userinfo regex"))
}
fn re_named() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(&named_pat()).expect("valid named_secret regex"))
}
fn re_kb_open() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(&kb_open_pat()).expect("valid key_block_open regex"))
}
fn re_pref_tail() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(&pref_tail_pat()).expect("valid token_prefix_tail regex"))
}
fn re_url_tail() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(URL_TAIL_PAT).expect("valid url_userinfo_tail regex"))
}
fn re_aws() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(AWS_PAT).expect("valid aws_sts regex"))
}
fn re_webhook() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(WEBHOOK_PAT).expect("valid discord_webhook regex"))
}
fn re_named_esc() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(&named_esc_pat()).expect("valid named_secret_escaped regex"))
}

fn re_vendor() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(VENDOR_PAT).expect("valid vendor regex"))
}
fn re_other() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(OTHER_PAT).expect("valid other tokens regex"))
}

fn re_pw() -> &'static [Regex; 3] {
    static R: OnceLock<[Regex; 3]> = OnceLock::new();
    R.get_or_init(|| {
        pw_pats().map(|pat| Regex::new(&pat).expect("valid spoken password regex"))
    })
}

/// Replace credentials with `<redacted>` in guaranteed O(N) time.
/// Returns the input borrowed untouched when no trigger pattern appears (never compiling
/// the replacement DFAs on clean snippets!). When a trigger hits, an ASCII `(?-u)`
/// `RegexSet` selects only the matching rule(s) and lazily compiles only those rules.
pub fn redact(text: &str) -> Cow<'_, str> {
    if text.is_empty() {
        return Cow::Borrowed(text);
    }
    if !trigger_re().is_match(text.as_bytes()) {
        return Cow::Borrowed(text);
    }
    apply_redactions_cow(text)
}

fn apply_redactions_cow(text: &str) -> Cow<'_, str> {
    let hits = rule_set().matches(text.as_bytes());
    if !hits.matched_any() {
        return Cow::Borrowed(text);
    }
    let mut s = Cow::Borrowed(text);
    if hits.matched(0) {
        s = Cow::Owned(re_kb_full().replace_all(&s, "${1}<redacted>${2}").into_owned());
    }
    if hits.matched(1) {
        s = Cow::Owned(re_bearer().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(2) {
        s = Cow::Owned(re_auth().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(3) {
        s = Cow::Owned(re_tok().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(4) {
        s = Cow::Owned(re_stripe().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(5) {
        s = Cow::Owned(re_google().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(6) {
        s = Cow::Owned(re_jwt().replace_all(&s, "${1}.<redacted>").into_owned());
    }
    if hits.matched(7) {
        s = Cow::Owned(re_url().replace_all(&s, "${1}://${2}:<redacted>@").into_owned());
    }
    if hits.matched(8) {
        s = Cow::Owned(re_named().replace_all(&s, "${1}${2}<redacted>").into_owned());
    }
    // EXTRA_REDACTIONS (preview truncations, AWS STS, Discord webhooks, JSON-escaped secrets)
    if hits.matched(9) {
        // The first block left open: a complete one before it already reads `<redacted>`.
        let open = re_kb_open()
            .find_iter(&s)
            .map(|m| m.end())
            .find(|&end| end < s.len() && !s[end..].starts_with("<redacted>"));
        if let Some(end) = open {
            s = Cow::Owned(format!("{}<redacted>", &s[..end]));
        }
    }
    if hits.matched(10) {
        s = Cow::Owned(re_pref_tail().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(11) {
        s = Cow::Owned(
            re_url_tail()
                .replace_all(&s, |caps: &Captures| {
                    let tail = &caps[2];
                    if (1..=5).contains(&tail.len()) && tail.bytes().all(|b| b.is_ascii_digit()) {
                        caps[0].to_string()
                    } else {
                        format!("{}<redacted>", &caps[1])
                    }
                })
                .into_owned(),
        );
    }
    if hits.matched(12) {
        s = Cow::Owned(re_aws().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(13) {
        s = Cow::Owned(re_webhook().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(14) {
        s = Cow::Owned(re_named_esc().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(15) {
        s = Cow::Owned(re_vendor().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(16) {
        s = Cow::Owned(re_other().replace_all(&s, "${1}<redacted>").into_owned());
    }
    if hits.matched(17) {
        let [next, later, before] = re_pw();
        // Twice further on, for "x or y".
        for rule in [next, later, later] {
            if let Cow::Owned(masked) = rule.replace_all(&s, "${1}<redacted>") {
                s = Cow::Owned(masked);
            }
        }
        let masked = before.replace_all(&s, |caps: &Captures| {
            if caps[2].contains(|c: char| c.is_ascii_digit() || "@#$%^&".contains(c)) {
                format!("{}<redacted>{}", &caps[1], &caps[3])
            } else {
                caps[0].to_string()
            }
        });
        if let Cow::Owned(masked) = masked {
            s = Cow::Owned(masked);
        }
    }
    s
}

#[allow(dead_code)]
pub fn apply_redactions(text: &str) -> String {
    apply_redactions_cow(text).into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fast_path_returns_borrowed_without_trigger() {
        let plain = "normal debugging text about tantivy segments and zstd frames";
        assert!(matches!(redact(plain), Cow::Borrowed(_)));
    }

    #[test]
    fn redacts_all_secret_classes_and_preserves_ports() {
        let fake_pass = ["super", "secret", "1234"].join("");
        assert_eq!(
            redact(&format!("PGPASSWORD={fake_pass}")),
            "PGPASSWORD=<redacted>"
        );
        let fake_db = format!("postgres+psycopg2://user:{fake_pass}@example.com:5432/app");
        assert_eq!(
            redact(&fake_db),
            "postgres+psycopg2://user:<redacted>@example.com:5432/app"
        );
        // Host:port at end of string must NOT be redacted (<= 5 digits)
        assert_eq!(
            redact("http://example.com:5432"),
            "http://example.com:5432"
        );
        // Long non-port tail after user: at end of preview IS redacted
        assert_eq!(
            redact(&format!("https://user:{fake_pass}")),
            "https://user:<redacted>"
        );
        let fake_gh = format!(r#"\"github_token\": \"{fake_pass}\""#);
        assert_eq!(
            redact(&fake_gh),
            r#"\"github_token\": \"<redacted>\""#
        );
        let fake_jwt = [
            ["eyJ", "hbGciOiJIUzI1NiJ9"].join(""),
            ["eyJ", "zdWIiOiIxMjM0NTY3ODkwIn0"].join(""),
            ["abc123", "def456"].join(""),
        ]
        .join(".");
        assert_eq!(
            redact(&format!("Bearer {fake_jwt}")),
            "Bearer <redacted>"
        );
        let fake_sk = ["sk", "-", "1234567890", "abcdef"].join("");
        assert_eq!(
            redact(&format!("token {fake_sk}")),
            "token sk-<redacted>"
        );
        let fake_stripe = ["sk_", "live_", "1234567890"].join("");
        assert_eq!(
            redact(&format!("key {fake_stripe}")),
            "key sk_live_<redacted>"
        );
        let fake_sts = ["AS", "IA", "1234567890", "ABCDEF"].join("");
        assert_eq!(
            redact(&format!("sts {fake_sts}")),
            "sts ASIA<redacted>"
        );
        for start in ["xai-", "gsk_", "hf_", "npm_", "sbp_", "phx_", "whsec_", "r8_", "fc-", "vcp_", "re_A1b2C3d4_"] {
            let shown = format!("use {start}<redacted> here");
            assert_eq!(redact(&format!("use {start}{} here", "Zq7".repeat(8))), shown);
        }
        let bot = format!("M{}.{}.{}", "Tk5".repeat(8), "Gx_1a2", "Vb8".repeat(10));
        let google = format!("GOCSPX-{}", "a_B-9".repeat(6));
        let tailscale = format!("tskey-auth-k1A2-{}", "Rt4".repeat(8));
        let supabase = format!("sb_{}_{}", "secret", "Zq7-_x".repeat(5));
        for token in [bot, google, tailscale, supabase] {
            assert_eq!(redact(&format!("use {token} here")), "use <redacted> here");
        }
        assert!(matches!(redact("hf_hub_download_with_retries re_match_every_thing_here"), Cow::Borrowed(_)));
        // A token after an encoded separator, whose last character is a word character.
        for sep in ["\\n", "\\u000a", "\\x0a", "%0A", "\x1b[31m", "\\u001b[1;31m"] {
            for (secret, shown) in [
                (fake_sk.as_str(), "sk-<redacted>"),
                (fake_stripe.as_str(), "sk_live_<redacted>"),
                (fake_sts.as_str(), "ASIA<redacted>"),
                (&fake_sk[..6], "sk-<redacted>"),
            ] {
                assert_eq!(
                    redact(&format!("line one{sep}{secret}")),
                    format!("line one{sep}{shown}")
                );
            }
        }
        // A value runs on through an escaped newline, and takes the next name's value with it.
        for (text, shown) in [
            (
                format!(r"Authorization: Bearer {fake_pass}\r\nx-api-key: {fake_pass}"),
                "Authorization: Bearer <redacted>",
            ),
            (
                format!(r#"{{\"Authorization\": \"Basic {fake_pass}\"}}"#),
                r#"{\"Authorization\": \"Basic <redacted>"#,
            ),
            (
                format!(r"password: a\napi_key: {fake_pass} left"),
                "password: <redacted> left",
            ),
            (
                format!(r"password=a\n{fake_pass} left"),
                "password=<redacted> left",
            ),
        ] {
            assert_eq!(redact(&text), shown);
        }
        for quote in ["\"", "\\\"", "'"] {
            for gap in [r"\n\t", "%0A%09", r"\nclient.", r"\n[prod]"] {
                for name in ["token", "Authorization"] {
                    for eq in [": ", " = ", &format!("{quote}: {quote}")] {
                        let text = format!(
                            "{{{quote}{name}{quote}: {quote}abcd{gap}api_key{eq}{fake_pass}"
                        );
                        assert!(!redact(&text).contains(&fake_pass), "{name}{gap}{eq}");
                    }
                }
            }
        }
        // A cut-off key block after a complete one.
        let (open, close) = (
            ["-----BEGIN PRIV", "ATE KEY-----"].join(""),
            ["-----END PRIV", "ATE KEY-----"].join(""),
        );
        assert_eq!(
            redact(&format!("{open}aa{close} {open}{fake_pass}")),
            format!("{open}<redacted>{close} {open}<redacted>")
        );
        // Passwords typed in plain words, the same cases as tests/test_session_search.py.
        let pass = ["zebra", "917"].join("");
        for text in [
            "sudo pw is {} everywhere", "pw {}", "password: {}&3 ok", "pw: {}", "pw={}",
            "my login password is `{}`", "the password for the demo site is {}",
            "password for me@example.test should be {}", "passphrase is maybe {}?",
            "change the pw to \"{}\"", "{} is sudo pw", "{} is my password.",
            "go. {} is pw everywhere", "password {} is now {}", "**password:** {}",
            "**Password**: {}", "my password's {}", "password: it's {}",
            "the password is actually {}", "use {} as the password",
            "{} is the admin account password", "password for the demo site (staging) is {}",
            "password for bob, the admin, is {}", "password - {}", "password, {}",
            "pw \u{2192} {}", "| password | {} |", "password is\n{}", "password\u{00a0}is {}",
            "the password on the wm box for the root user account is {}",
            "passwords are {} and {}", "pw is abc123\u{00e9}{}", "pw is x'{}",
            "password is {}\\more9", "\u{200d}pw {}",
        ] {
            let shown = redact(&text.replace("{}", &pass)).into_owned();
            assert!(!shown.contains(&pass) && shown.contains("<redacted>"), "{shown}");
        }
        for text in [
            "password is required for step 2", "the pw is wrong", "run pwd in /srv/x1",
            "v2.1 is password-protected", "a password manager is fine",
        ] {
            assert_eq!(redact(text), text);
        }
        let words = r"C:\repo\disk-usage-report task-management-dashboard highs_and_lows_total";
        assert_eq!(redact(words), words);
        // Trigger false positive (< 4-char value after `token =`) stays borrowed with 0 allocations.
        assert!(matches!(redact("token = abc"), Cow::Borrowed("token = abc")));
    }
}
