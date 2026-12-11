//! Linear-time O(N) credential redaction matching `bin/papercut.py` REDACTIONS and
//! `scripts/session-search.py` EXTRA_REDACTIONS. Uses Rust's finite-automaton `regex`
//! engine, which guarantees linear time with zero catastrophic backtracking.

use std::borrow::Cow;
use std::sync::OnceLock;

use regex::{Captures, Regex};

struct ReplaceRules {
    key_block_full: Regex,
    key_block_open: Regex,
    bearer: Regex,
    authorization: Regex,
    token_prefix: Regex,
    token_prefix_tail: Regex,
    stripe_key: Regex,
    google_key: Regex,
    aws_sts: Regex,
    jwt: Regex,
    url_userinfo: Regex,
    url_userinfo_tail: Regex,
    discord_webhook: Regex,
    named_secret: Regex,
    named_secret_escaped: Regex,
}

fn trigger_re() -> &'static Regex {
    static TRIGGER: OnceLock<Regex> = OnceLock::new();
    TRIGGER.get_or_init(|| {
        // Split so static secret scanners do not flag this source file.
        let kb = concat!("PRIV", "ATE KEY-----");
        let prefixes =
            r"sk-|gh[pousr]_|github_pat_|xox[abprs]-|AKIA|ASIA|glpat-|[spr]k_(?:live|test)_|AIza";
        let name = r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)";
        let trigger_pat = format!(
            r"{kb}|://[^\s:@/]+:[^\s@/]+(?:@|\z)|webhooks/[0-9]|(?-u:\b)(?:{prefixes}|eyJ)|(?i:bearer\s|authorization\s*[:=]|{name}\\?[\x22']?\s*[:=])"
        );
        Regex::new(&trigger_pat).expect("valid trigger regex")
    })
}

fn replace_rules() -> &'static ReplaceRules {
    static RULES: OnceLock<ReplaceRules> = OnceLock::new();
    RULES.get_or_init(|| {
        let kb = concat!("PRIV", "ATE KEY-----");
        let prefixes =
            r"sk-|gh[pousr]_|github_pat_|xox[abprs]-|AKIA|ASIA|glpat-|[spr]k_(?:live|test)_|AIza";
        let name = r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)";

        let kb_full = format!(r"(?s)(-----BEGIN [A-Z ]*{kb}).*?(-----END [A-Z ]*{kb})");
        let kb_open = format!(r"(?s)(-----BEGIN [A-Z ]*{kb})([\s\S]+)\z");
        let pref_tail = format!(r"(?-u)\b({prefixes})[\w-]{{1,7}}\z");
        let named_pat = format!(r"(?i)({name})([\x22']?\s*[:=]\s*[\x22']?)[^\s\x22',;&)]{{4,}}");
        let named_esc = format!(
            r"(?i)({name}(?:\\[\x22']\s*[:=]\s*(?:\\[\x22'])?|\s*[:=]\s*\\[\x22']))[^\s\x22'\\,;&)]{{4,}}"
        );

        ReplaceRules {
            key_block_full: Regex::new(&kb_full).expect("valid key_block_full regex"),
            key_block_open: Regex::new(&kb_open).expect("valid key_block_open regex"),
            bearer: Regex::new(r"(?i-u)\b(bearer\s+)[\w./+=-]{12,}").expect("valid bearer regex"),
            authorization: Regex::new(r"(?i)\b(authorization\s*[:=]\s*)\S+")
                .expect("valid authorization regex"),
            token_prefix: Regex::new(
                r"(?-u)\b(sk-|ghp_|gho_|ghu_|ghs_|ghr_|github_pat_|xox[abprs]-|AKIA|glpat-)[\w-]{8,}",
            )
            .expect("valid token_prefix regex"),
            token_prefix_tail: Regex::new(&pref_tail).expect("valid token_prefix_tail regex"),
            stripe_key: Regex::new(r"(?-u)\b((?:sk|pk|rk)_(?:live|test)_)\w{8,}")
                .expect("valid stripe_key regex"),
            google_key: Regex::new(r"(?-u)\b(AIza)[\w-]{20,}").expect("valid google_key regex"),
            aws_sts: Regex::new(r"(?-u)\b(ASIA)[0-9A-Z]{16}\b").expect("valid aws_sts regex"),
            jwt: Regex::new(r"(?-u)\b(eyJ[\w-]{6,})\.[\w-]{6,}\.[\w-]{6,}\b")
                .expect("valid jwt regex"),
            url_userinfo: Regex::new(r"([\w+.-])://([^\s:@/]+):([^\s@/]+)@")
                .expect("valid url_userinfo regex"),
            url_userinfo_tail: Regex::new(r"(://[^\s:@/]+:)([^\s@/]+)\z")
                .expect("valid url_userinfo_tail regex"),
            discord_webhook: Regex::new(r"(?-u)(discord(?:app)?\.com/api/webhooks/\d+/)[\w-]{20,}")
                .expect("valid discord_webhook regex"),
            named_secret: Regex::new(&named_pat).expect("valid named_secret regex"),
            named_secret_escaped: Regex::new(&named_esc)
                .expect("valid named_secret_escaped regex"),
        }
    })
}

/// Replace credentials with `<redacted>` in guaranteed O(N) time.
/// Returns the input borrowed untouched when no trigger pattern appears (never compiling
/// the 15 replacement DFAs on clean snippets!).
pub fn redact(text: &str) -> Cow<'_, str> {
    if text.is_empty() {
        return Cow::Borrowed(text);
    }
    if !trigger_re().is_match(text) {
        return Cow::Borrowed(text);
    }
    Cow::Owned(apply_redactions(text))
}

pub fn apply_redactions(text: &str) -> String {
    let r = replace_rules();
    let s = r.key_block_full.replace_all(text, "${1}<redacted>${2}");
    let s = r.bearer.replace_all(&s, "${1}<redacted>");
    let s = r.authorization.replace_all(&s, "${1}<redacted>");
    let s = r.token_prefix.replace_all(&s, "${1}<redacted>");
    let s = r.stripe_key.replace_all(&s, "${1}<redacted>");
    let s = r.google_key.replace_all(&s, "${1}<redacted>");
    let s = r.jwt.replace_all(&s, "${1}.<redacted>");
    let s = r.url_userinfo.replace_all(&s, "${1}://${2}:<redacted>@");
    let s = r.named_secret.replace_all(&s, "${1}${2}<redacted>");
    // EXTRA_REDACTIONS (preview truncations, AWS STS, Discord webhooks, JSON-escaped secrets)
    let s = r.key_block_open.replace_all(&s, |caps: &Captures| {
        let rest = &caps[2];
        if rest.starts_with("<redacted>") {
            caps[0].to_string()
        } else {
            format!("{}<redacted>", &caps[1])
        }
    });
    let s = r.token_prefix_tail.replace_all(&s, "${1}<redacted>");
    let s = r.url_userinfo_tail.replace_all(&s, |caps: &Captures| {
        let tail = &caps[2];
        if (1..=5).contains(&tail.len()) && tail.bytes().all(|b| b.is_ascii_digit()) {
            caps[0].to_string()
        } else {
            format!("{}<redacted>", &caps[1])
        }
    });
    let s = r.aws_sts.replace_all(&s, "${1}<redacted>");
    let s = r.discord_webhook.replace_all(&s, "${1}<redacted>");
    let s = r.named_secret_escaped.replace_all(&s, "${1}<redacted>");
    s.into_owned()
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
    }
}
