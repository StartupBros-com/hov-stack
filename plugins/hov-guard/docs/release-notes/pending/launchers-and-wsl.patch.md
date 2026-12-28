## Highlights

- A delete that runs through another program is now checked like the delete itself: uv run, doppler run, systemd-run, tmux, watch and many more.
- On Windows, a delete that is sent into WSL is now checked, and an ordinary command that starts WSL runs exactly as typed.
- A database or cloud delete inside a container's shell is now stopped, as it already was without the shell.

## Details

- `systemd-run --user rm -rf /home/me` and `tmux new -d "rm -rf /home/me"` went through until 0.1.13, and so did `uv run hcloud server delete web`, `doppler run -- terraform destroy` and `docker exec db sh -c 'dropdb shop'`. What such a program starts now goes through the same rules as the plain command, with the same way to allow it.
- What is sent elsewhere by `wsl`, `sshpass`, `vast-ssh`, `tailscale ssh`, `gcloud compute ssh` or `fly ssh console` is judged like a command over `ssh`.
- In a container or a sandbox only what reaches beyond its own files counts: a cloud, a database, a repository. Nothing counts there when the network is off.
- In a login shell (`bash -lc`), `systemd-run`, `tmux`, `screen` and `runuser`, the check inside `rm` may not be there. So a recursive `rm` of a folder that is only in a variable is refused there, as it was under `sudo`. Write the folder out, or run the `rm` without them.
- We asked the new version about 15,011 commands that our own agents had run. One answer changed: a database schema dropped through `docker exec ... sh -c`, which was already refused without the `sh -c`.
- Still not checked: `chroot`, `nsenter`, `at`, a folder of yours that a container has mounted, and a script that `ssh` or `wsl` is only given the name of.
