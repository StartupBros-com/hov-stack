## Highlights

- `wsl-cdp login TAB` signs an agent back in to a site whose session has ended, using a login you saved for agents. It is off until you set it up.

## Upgrade

Nothing to do, and nothing changes unless you set `WSL_CDP_LOGIN_CMD` to a program that hands out the logins you choose. See "Saved logins" in the README.

## Details

- It types only on an https page whose host your program has a login for, handles user name, password and one-time code on one page or several, and prints the address it ends on, never the login.
- Each step is sent once. After a site refuses the password, that host is left alone until `login --retry`.
- CAPTCHAs, passkeys, sign-up and change-password forms, and forms inside a frame are left for you, with a line saying what is needed.
