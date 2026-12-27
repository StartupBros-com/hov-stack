package main

import (
	"iter"
	"maps"
	"regexp"
	"slices"
	"strings"
)

// winValues are the variables a PowerShell text has given a value that is written out in it:
// one text, or the texts of a list.
type winValues struct {
	of    map[string][]string
	text  string          // all of it, "" when that is not at hand
	never map[string]bool // what neverGiven has said
}

// winUnknown stands for a part of a path that the text does not tell.
const winUnknown = "$-"

var (
	winSets   = regexp.MustCompile(`(?i)^(?:\[[\w.\[\], ]+\]\s*)*\$\{?(?:(?:script|global|local|private):)?(\w+)\}?\s*([-+*/%?]*)=`)
	winEach   = regexp.MustCompile(`(?i)^foreach\s*\(\s*(?:\[[\w.\[\]]+\]\s*)?\$\{?(\w+)\}?\s+in\b`)
	winTakes  = regexp.MustCompile(`(?i)^(?:(?:(?:function|filter)\s+[\w:-]+\s*|param\s*)\(|\$\w+(?:\s*,\s*\$\w+)+\s*=)`)
	winJoins  = regexp.MustCompile(`(?i)^join-path\s+`)
	winNamed  = regexp.MustCompile(`\$(?:\{(\w+)\}|(\w+))`)
	winBare   = regexp.MustCompile(`^(?:\$\{\w+\}|[^\s,()"';|&{}=])+`)
	winOne    = regexp.MustCompile(`^\$(?:\{\w+\}|\w+(?::\w+)?)$`)
	winWorks  = regexp.MustCompile(`^\$(?:\{\w+\}|[\w:]*\w)(?:[^\w:\\/$-]|::)`) // $p.Parent, $p[0], $a+$b
	winWorked = regexp.MustCompile(`(?i)^\s*("[^"]*"|\$(?:\{\w+\}|\w+))\s+-[a-z]+\s[^()]*$`)
	winItself = regexp.MustCompile(`(?i)^\$\{?(?:_|psitem|args|input|matches|pid|home|pwd|host|profile|psscriptroot|pscommandpath|this|pshome|true|false)\}?$`) // PowerShell sets these
	// What can set a variable without its name in the text: a parameter, a file or a text that is run.
	winBrings = regexp.MustCompile(`(?im)\bparam\s*\(|\b(?:function|filter)\s+[\w:-]+\s*\(|(?:^|[;{(&|])\s*\.\s+\S|\b(?:iex|invoke-expression)\b`)
	winGiven  = regexp.MustCompile(`(?i)^\s*(?:[-+*/%?]*=|in\b|,|\+\+|--)`)
	winEnds   = regexp.MustCompile(`^\s*(?:[)};|]|$)`)
)

// winReader goes through one statement from left to right.
type winReader struct {
	values winValues
	text   string
	closes map[int]int // where each bracket ends
	open   []int       // the brackets that do not
	piped  bool        // the statement goes on behind a |
	out    strings.Builder
	at     int // how far out goes
}

func newWinReader(values winValues, text string, piped bool) *winReader {
	r := &winReader{values: values, text: text, piped: piped, closes: map[int]int{}}
	for i := 0; i < len(text); i++ {
		switch c := text[i]; c {
		case '(':
			r.open = append(r.open, i)
		case ')':
			if n := len(r.open); n > 0 {
				r.closes[r.open[n-1]] = i
				r.open = r.open[:n-1]
			}
		case '"', '\'':
			if n := strings.IndexByte(text[i+1:], c); n >= 0 {
				i += n + 1
			}
		}
	}
	return r
}

// in gives a statement with the values written out and each Join-Path put together, and takes
// in what the statement sets.
func (v winValues) in(statement string, piped bool) string {
	if !strings.ContainsAny(statement, "$(") && !strings.Contains(strings.ToLower(statement), "join-path") {
		return statement
	}
	r := newWinReader(v, statement, piped)
	known := len(statement)
	if n := len(r.open); piped && n > 0 { // Remove-Item ($p | Split-Path): $p itself stays
		known = r.open[n-1]
	}
	r.read(0, known)
	return r.out.String() + statement[min(r.at, len(statement)):]
}

// winWritten gives the texts of a statement that is nothing but texts.
func winWritten(statement string) (texts string, ok bool) {
	values, end, ok := newWinReader(winValues{never: map[string]bool{}}, statement, false).list(0, 0)
	return winQuotes(values), ok && strings.TrimSpace(statement[end:]) == ""
}

func (r *winReader) read(i, to int) {
	for i < to {
		rest, c := r.text[i:to], r.text[i]
		if i == 0 || !winLetter(r.text[i-1]) {
			if m := winEach.FindStringSubmatchIndex(rest); m != nil {
				i = r.given(rest[m[2]:m[3]], i, i+m[1], true)
				continue
			}
			if m := winSets.FindStringSubmatchIndex(rest); m != nil {
				i = r.given(rest[m[2]:m[3]], i, i+m[1], m[4] == m[5])
				continue
			}
			if m := winTakes.FindString(rest); m != "" { // what a function is handed is not known
				end := i + len(m)
				if m[len(m)-1] == '(' {
					end = min(r.close(end-1), to)
				}
				for _, name := range winNamed.FindAllStringSubmatch(r.text[i:end], -1) {
					delete(r.values.of, strings.ToLower(name[1]+name[2]))
				}
				r.out.WriteString(r.text[i:end])
				i = end
				continue
			}
			if m := winJoins.FindString(rest); m != "" {
				values, end := r.join(i+len(m), 0)
				r.out.WriteString(winQuotes(values))
				i = end
				continue
			}
			if c == '(' && (i == 0 || strings.IndexByte(")]$@", r.text[i-1]) < 0) {
				values, end := r.operand(i, 0, true)
				if m := winWorked.FindStringSubmatch(r.text[i+1 : max(i+1, r.close(i)-1)]); values == nil && m != nil && r.spelled(strings.Trim(m[1], `"`), true) != nil {
					values = []string{winUnknown} // ($p -replace "a", "b") is not $p
				}
				if values != nil && end <= to {
					r.out.WriteString(winQuotes(values))
					i = end
					continue
				}
			}
		}
		n, quoted := 1, false
		if c == '"' || c == '\'' {
			if n = strings.IndexByte(rest[1:], c) + 2; n == 1 {
				r.out.WriteByte(c)
				i++
				continue
			}
			quoted = true
		} else if word := winBare.FindString(rest); word != "" {
			n = len(word)
		}
		piece := rest[:n]
		if c != '\'' {
			if values := r.spelled(strings.Trim(piece, `"`), quoted); values != nil {
				piece = winQuotes(values)
			}
		}
		r.out.WriteString(piece)
		i += n
	}
	r.at = i
}

// given takes in what a variable is set to, from the place behind the = or the in. Anything
// that has to be worked out is not known.
func (r *winReader) given(name string, at, from int, whole bool) int {
	name = strings.ToLower(name)
	r.out.WriteString(r.text[at:from])
	values, end, ok := r.list(from, 0)
	if !ok || !whole || r.piped && strings.TrimSpace(r.text[end:]) == "" {
		delete(r.values.of, name)
		return from
	}
	r.read(from, end)
	r.values.of[name] = values
	return end
}

// list reads a value: a Join-Path, or texts with a comma or a + between them.
func (r *winReader) list(i, depth int) (values []string, end int, ok bool) {
	i = r.behindSpace(i)
	if m := winJoins.FindString(r.text[i:]); m != "" {
		values, end = r.join(i+len(m), depth)
		return values, end, true
	}
	known, adds := false, false
	for i < len(r.text) {
		var one []string
		word := i
		if one, i = r.operand(i, depth, false); one != nil {
			known = true
			if adds && r.neverSet(r.text[word:i]) {
				one = []string{""}
			}
		} else {
			one = []string{winUnknown}
		}
		if n := len(values); adds && n == 1 {
			values = winEvery(values, "", one)
		} else {
			values = append(values, one...)
		}
		next := r.behindSpace(i)
		if next == len(r.text) || r.text[next] != ',' && r.text[next] != '+' {
			return values, i, known && values != nil && winEnds.MatchString(r.text[i:])
		}
		adds = r.text[next] == '+'
		i = r.behindSpace(next + 1)
	}
	return nil, i, false
}

// join reads what a Join-Path is handed. A part that is not known stays in the path as such,
// so that the folder above it is not taken for the whole.
func (r *winReader) join(i, depth int) (values []string, end int) {
	const path, child, none = 0, 1, 2
	var named [2][]string
	var rest [][]string
	to := -1
	for i = r.behindSpace(i); i < len(r.text) && strings.IndexByte(")};|", r.text[i]) < 0; i = r.behindSpace(i) {
		if r.text[i] == '-' {
			option, _, _ := strings.Cut(winBare.FindString(r.text[i:]), ":")
			i += len(option)
			if i < len(r.text) && r.text[i] == ':' {
				i++
			}
			switch option = strings.ToLower(option[1:]); {
			case strings.HasPrefix("path", option):
				to = path
			case strings.HasPrefix("childpath", option):
				to = child
			case strings.HasPrefix("resolve", option), strings.HasPrefix("verbose", option), strings.HasPrefix("additionalchildpath", option):
				to = -1
			default:
				to = none
			}
			continue
		}
		var one []string
		for more := true; more && i < len(r.text); {
			next, end := r.operand(i, depth, true)
			if next == nil {
				next = []string{winUnknown}
			} else if r.neverSet(r.text[i:end]) {
				next = []string{""}
			}
			one = append(one, next...)
			i = r.behindSpace(end)
			if more = i < len(r.text) && r.text[i] == ','; more {
				i = r.behindSpace(i + 1)
			}
		}
		switch to {
		case path, child:
			named[to] = one
		case -1:
			rest = append(rest, one)
		}
		to = -1
	}
	for at := range named {
		if named[at] == nil {
			if len(rest) == 0 {
				return []string{winUnknown}, i
			}
			named[at], rest = rest[0], rest[1:]
		}
	}
	values = named[path]
	for _, more := range append([][]string{named[child]}, rest...) {
		values = winEvery(values, `\`, more)
	}
	if values == nil {
		values = []string{winUnknown}
	}
	return values, i
}

// operand reads one value, nil when it has to be worked out. A word without quotes is a text
// only where a command is handed something.
func (r *winReader) operand(i, depth int, handed bool) (values []string, end int) {
	s := r.text
	switch c := s[i]; {
	case c == '"' || c == '\'':
		n := strings.IndexByte(s[i+1:], c)
		if n < 0 {
			return nil, len(s)
		}
		end = i + n + 2
		if inner := s[i+1 : end-1]; c == '"' {
			values = r.spelled(inner, true)
			if values == nil {
				values = []string{inner}
			}
		} else if !strings.ContainsAny(inner, `"$`) {
			values = []string{inner}
		}
	case c == '(' || strings.HasPrefix(s[i:], "@("):
		inner := i + strings.IndexByte(s[i:], '(') + 1
		end = r.close(inner - 1)
		if depth < 20 {
			if all, at, ok := r.list(inner, depth+1); ok && r.behindSpace(at) == end-1 {
				values = all
			}
		}
	default:
		word := winBare.FindString(s[i:])
		if word == "" {
			return nil, i + 1
		}
		end = i + len(word)
		if winOne.MatchString(word) || handed && !winWorks.MatchString(word) && !strings.ContainsAny(word, "[@") {
			values = r.spelled(word, false)
			if values == nil {
				values = []string{word}
			}
		}
	}
	for end < len(s) && strings.IndexByte(" \t\r\n,){};|&=", s[end]) < 0 { // "a".Trim(), [guid]::NewGuid()
		values = nil
		switch word := winBare.FindString(s[end:]); {
		case s[end] == '(':
			end = r.close(end)
		case word != "":
			end += len(word)
		default:
			if n := strings.IndexByte(s[end+1:], s[end]); n >= 0 {
				end += n
			}
			end++
		}
	}
	return values, min(end, len(s))
}

// spelled writes the values into a word or a quoted text, nil when none is in it.
func (r *winReader) spelled(text string, quoted bool) []string {
	if len(r.values.of) == 0 || !quoted && winWorks.MatchString(text) {
		return nil
	}
	out, end := []string{""}, 0
	for _, at := range winNamed.FindAllStringSubmatchIndex(text, -1) {
		name := strings.ToLower(strings.Trim(text[at[0]+1:at[1]], "{}"))
		values := r.values.of[name]
		if values == nil || strings.HasPrefix(text[at[1]:], ":") { // $env:p
			continue
		}
		if out = winEvery(winEvery(out, "", []string{text[end:at[0]]}), "", values); out == nil {
			return nil
		}
		end = at[1]
	}
	if end == 0 {
		return nil
	}
	return winEvery(out, "", []string{text[end:]})
}

// neverSet says that a word is a variable nothing in the text gives a value. It is empty, and
// Join-Path $HOME $name is the home folder.
func (r *winReader) neverSet(word string) bool {
	m := winNamed.FindStringSubmatch(word)
	if m == nil || m[0] != strings.Trim(word, `"`) || winItself.MatchString(m[0]) {
		return false
	}
	name := strings.ToLower(m[1] + m[2])
	never, known := r.values.never[name]
	if !known {
		never = r.values.neverGiven(name)
		r.values.never[name] = never
	}
	return never
}

func (v winValues) neverGiven(name string) bool {
	text := v.text
	if text == "" || winBrings.MatchString(text) {
		return false
	}
	for _, at := range regexp.MustCompile(`(?i)\b`+name+`\b`).FindAllStringIndex(text, -1) {
		if at[0] == 0 || text[at[0]-1] != '$' || at[0] > 1 && text[at[0]-2] == ']' || winGiven.MatchString(text[at[1]:]) {
			return false // -OutVariable name, [ref]$name, $name = 1
		}
	}
	return true
}

// winRows writes a list with a text on each line as one line: a new line ends a statement
// everywhere else.
func winRows(text string) string {
	if !strings.Contains(text, "@(") || !strings.Contains(text, "\n") {
		return text
	}
	var out strings.Builder
	end := 0
	for open, shut := range newWinReader(winValues{}, text, false).inOrder() {
		if open < end || open == 0 || text[open-1] != '@' {
			continue
		}
		var rows []string
		for _, row := range strings.Split(text[open+1:shut], "\n") {
			if row = strings.TrimRight(strings.TrimSpace(row), ", \t"); row == "" {
				continue
			}
			if _, ok := winWritten(row); !ok {
				rows = nil
				break
			}
			rows = append(rows, row)
		}
		if rows != nil {
			out.WriteString(text[end:open+1] + strings.Join(rows, ", "))
			end = shut
		}
	}
	return out.String() + text[end:]
}

// inOrder gives the brackets that open and close, from left to right.
func (r *winReader) inOrder() iter.Seq2[int, int] {
	return func(yield func(int, int) bool) {
		for _, open := range slices.Sorted(maps.Keys(r.closes)) {
			if !yield(open, r.closes[open]) {
				return
			}
		}
	}
}

// winEvery puts every second text behind every first, nil when that gets out of hand:
// $a = "$a$a" doubles each time.
func winEvery(first []string, between string, second []string) (out []string) {
	size := 0
	for _, a := range first {
		for _, b := range second {
			if size += len(a) + len(b) + 1; size > 4<<10 {
				return nil
			}
			out = append(out, a+between+b)
		}
	}
	return out
}

func winQuotes(values []string) string { return `"` + strings.Join(values, `", "`) + `"` }

func winLetter(c byte) bool {
	return c == '_' || c == '-' || c >= '0' && c <= '9' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
}

// close gives the place behind the bracket that opens at i.
func (r *winReader) close(i int) int {
	if end, ok := r.closes[i]; ok {
		return end + 1
	}
	return len(r.text)
}

func (r *winReader) behindSpace(i int) int {
	for i < len(r.text) && strings.IndexByte(" \t\r\n", r.text[i]) >= 0 {
		i++
	}
	return i
}
