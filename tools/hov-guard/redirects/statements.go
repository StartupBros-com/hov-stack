package main

import "strings"

// Recognize a narrow statement grammar, not SQL substrings. Stop rather
// than resynchronize inside unfamiliar client directives, escapes, dollar
// strings or bulk input. Non-matches remain review, not a read-only verdict.
func sqlRemoval(text, tool string) bool {
	mysql := tool == "mysql" || tool == "mariadb"
	var stmt []string
	for {
		text = strings.TrimLeft(text, " \n\t\r\f")
		switch {
		case text == "" || text[0] == ';':
			if len(stmt) > 0 {
				if stmt[0] == "COPY" || stmt[0] == "DELIMITER" {
					return false
				}
				if destructiveStatement(stmt, tool) {
					return true
				}
				stmt = stmt[:0]
			}
			if text == "" {
				return false
			}
			text = text[1:]
		case strings.HasPrefix(text, "--") || mysql && text[0] == '#':
			if mysql && text[0] == '-' && len(text) > 2 && text[2] > ' ' {
				return false
			}
			_, text, _ = strings.Cut(text, "\n")
		case strings.HasPrefix(text, "/*"):
			comment, rest, ok := strings.Cut(text[2:], "*/")
			if !ok || strings.Contains(comment, "/*") || mysql && strings.HasPrefix(comment, "!") {
				return false
			}
			text = rest
		case strings.ContainsRune("'\"`", rune(text[0])):
			quote := text[0]
			text = text[1:]
			for {
				end := strings.IndexByte(text, quote)
				if end < 0 || strings.ContainsAny(text[:end], `\`) {
					return false
				}
				text = text[end+1:]
				if len(text) == 0 || text[0] != quote {
					break
				}
				text = text[1:]
			}
			if quote == '\'' || mysql && quote == '"' {
				stmt = append(stmt, "?")
			} else {
				stmt = append(stmt, "_quoted")
			}
		case text[0] == '$' || text[0] == '\\' || text[0] == '[' || text[0] == ':':
			return false
		case sqlLetter(text[0]):
			i := 1
			for i < len(text) && (sqlLetter(text[i]) || text[i] >= '0' && text[i] <= '9') {
				i++
			}
			stmt, text = append(stmt, strings.ToUpper(text[:i])), text[i:]
		default:
			stmt, text = append(stmt, text[:1]), text[1:]
		}
	}
}

func sqlLetter(c byte) bool {
	return c == '_' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
}

func destructiveStatement(s []string, tool string) bool {
	if tool == "sqlite3" && (s[0] == "TRUNCATE" || s[0] == "DROP" && len(s) > 1 && s[1] != "TABLE") {
		return false
	}
	var target []string
	switch {
	case len(s) >= 3 && s[0] == "DROP":
		switch s[1] {
		case "TABLE", "SCHEMA", "DATABASE":
			target = s[2:]
		default:
			return false
		}
		if target[0] == "IF" {
			if len(target) < 3 || target[1] != "EXISTS" {
				return false
			}
			target = target[2:]
		}
	case len(s) >= 2 && s[0] == "TRUNCATE":
		target = s[1:]
		if target[0] == "TABLE" {
			target = target[1:]
		}
	case len(s) >= 3 && s[0] == "DELETE" && s[1] == "FROM":
		target = s[2:]
		// Only an unqualified deletion, not a condition or a limit.
		for len(target) >= 3 && sqlLetter(target[0][0]) && target[1] == "." {
			target = target[2:]
		}
		if len(target) != 1 {
			return false
		}
	default:
		return false
	}
	return len(target) > 0 && sqlLetter(target[0][0])
}
