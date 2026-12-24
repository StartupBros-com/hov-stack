## Highlights

- Agents can now get through Microsoft-style sign-ins by themselves: ones that offer a code before the password, and ones that ask "Stay signed in?" at the end.

## Upgrade

Nothing to do.

## Details

- After the user name, `wsl-cdp login` presses "Use your password", or "Other ways to sign in" and then that, when the page shows no password field.
- After the password, it answers Yes to "Stay signed in?". It then also counts a sign-out in a closed menu as proof that you are in; with none, or when the page still wants something, it says to read the page.
