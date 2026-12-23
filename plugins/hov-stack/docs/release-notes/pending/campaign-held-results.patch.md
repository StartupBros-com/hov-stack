## Highlights

- When you sync a search campaign, it now points out each better result your board holds back without quoting the rule that stops you.

## Details

`sync` reads two lines on a campaign's `BOARD.md`. `public:` is the best result anyone can download, as your own scorer printed it. `held:` is each result better than the one you have filed and what keeps it back. A missing line is named. A hold is printed back until it quotes the rule with its link or the operator's words with their date, or says `told the operator <YYYY-MM-DD>` or `no truthful wording`. `public: none` and `held: none` print nothing.
