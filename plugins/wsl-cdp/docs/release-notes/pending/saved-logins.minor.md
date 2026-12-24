## Highlights

- Agents can now sign back in by themselves when a site ends their session, using logins you saved for them. It is off until you set it up.

## Upgrade

Nothing to do, and nothing changes unless you set `WSL_CDP_LOGIN_CMD` to a program that hands out the logins you choose. See "Saved logins" in the README.

## Details

- `wsl-cdp login TAB` fills in only a form that says it is a sign-in form, on an https page whose host your program has a login for. It handles user name, password and one-time code on one page or several, and never prints them.
- It exits 0 only when the page then shows a way to sign out. When it cannot tell, it says so, and does not send that login there again for 12 hours.
- One session at a time signs in to a host. After `login` sees a host refuse a login, it does not send it there again until `login --retry`.
- CAPTCHAs, passkeys, sign-up and change-password forms, and forms inside a frame are left for you, with a line saying what is needed.
