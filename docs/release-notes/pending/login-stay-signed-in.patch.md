## Highlights

- Agents can now get through Microsoft-style sign-ins by themselves: ones that offer a code before the password, and ones that ask "Stay signed in?" at the end.

## Upgrade

Nothing to do.

## Details

- After the user name, `wsl-cdp login` presses "Use your password", or "Other ways to sign in" and then that, when the page shows no password field.
- After the password, it answers Yes to "Stay signed in?" and counts that as signed in, unless the next page asks for a code or an approval. No other question is answered.
