"""Prepare a checked plugin bump as a Git patch or bundle. Trusted local repositories only."""

import argparse
import ast
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path
from typing import Any, NoReturn

CHECK = "release/scripts/plugin-ci.sh"
CARD = ".claude-plugin/marketplace.json"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
NODE_PACKAGES = {
    "design-rails": "design-rails",
    "product-video": "@startupbros/product-video",
}
ISOLATED_GIT_ENV = {
    k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "BASH_ENV"
}
ISOLATED_GIT_ENV.update(
    GIT_NO_REPLACE_OBJECTS="1",
    GIT_CONFIG_GLOBAL=os.devnull,
    GIT_CONFIG_NOSYSTEM="1",
    GIT_TERMINAL_PROMPT="0",
)


def git(root: Path, *args: str, data: bytes = b"", index: Path | None = None) -> bytes:
    env = ISOLATED_GIT_ENV | {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    return subprocess.run(
        ["git", *args],
        cwd=root,
        # Missing objects in a partial clone must not trigger a promisor fetch.
        env=env,
        input=data,
        stdout=subprocess.PIPE,
        check=True,
        timeout=60,
    ).stdout


def oid(root: Path, *args: str) -> str:
    return git(root, *args).decode("ascii").strip()


def version(text: str) -> tuple[int, ...]:
    if not VERSION.fullmatch(text) or any(len(n) > 18 for n in text.split(".")):
        raise ValueError(f"invalid release version: {text!r}")
    return tuple(int(n) for n in text.split("."))


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def invalid_constant(value: str) -> NoReturn:
    raise ValueError(f"invalid JSON value: {value}")


def bump(raw: bytes, name: str, old: str, new: str) -> bytes:
    obj = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
    if (
        not isinstance(obj, dict)
        or obj.get("name") != name
        or obj.get("version") != old
    ):
        raise ValueError("plugin identity or manifest version mismatch")
    literal = json.dumps(old).encode()
    expected = obj | {"version": new}
    for match in re.finditer(rb'"version"\s*:\s*' + re.escape(literal), raw):
        end = match.end()
        result = raw[: end - len(literal)] + json.dumps(new).encode() + raw[end:]
        if json.loads(result) == expected:
            return result
    raise ValueError("cannot isolate manifest version")


def bump_project(raw: bytes, name: str, old: str, new: str) -> bytes:
    try:
        import tomllib
    except ModuleNotFoundError as exc:
        raise ValueError(f"{name} needs Python 3.11+ to check pyproject.toml") from exc

    try:
        data = tomllib.loads(raw.decode())
    except ValueError as exc:
        raise ValueError(f"invalid pyproject.toml: {exc}") from exc
    project = data.get("project")
    if (
        not isinstance(project, dict)
        or project.get("name") != name
        or project.get("version") != old
    ):
        raise ValueError("pyproject.toml project name or version mismatch")
    dynamic = project.get("dynamic", [])
    if not isinstance(dynamic, list) or "version" in dynamic:
        raise ValueError("expected a static project.version in pyproject.toml")
    # Preserve formatting. A lookalike in another table or a multiline string
    # cannot stand in for the actual project.version field.
    literal = f'version = "{old}"'.encode()
    if raw.splitlines().count(literal) != 1 or raw.count(literal) != 1:
        raise ValueError("expected one literal version in pyproject.toml")
    result = raw.replace(literal, f'version = "{new}"'.encode())
    project["version"] = new
    if tomllib.loads(result.decode()) != data:
        raise ValueError("cannot isolate pyproject.toml project.version")
    return result


def bump_module(raw: bytes, old: str, new: str) -> bytes:
    # These package initializers contain just a version and an optional docstring.
    # Never import them to discover the version.
    try:
        module = ast.parse(raw)
    except (SyntaxError, UnicodeError) as exc:
        raise ValueError(f"invalid __init__.py: {exc}") from exc
    body = module.body[1:] if ast.get_docstring(module) is not None else module.body
    literal = f'__version__ = "{old}"'.encode()
    if (
        len(body) != 1
        or not isinstance(body[0], ast.Assign)
        or len(body[0].targets) != 1
        or not isinstance(body[0].targets[0], ast.Name)
        or body[0].targets[0].id != "__version__"
        or not isinstance(body[0].value, ast.Constant)
        or body[0].value.value != old
        or raw.splitlines()[body[0].lineno - 1] != literal
        or raw.count(literal) != 1
    ):
        raise ValueError("expected a single matching __version__ in __init__.py")
    return raw.replace(literal, f'__version__ = "{new}"'.encode())


def manifests(plugin: Path) -> list[Path]:
    paths = [plugin / ".claude-plugin/plugin.json"]
    if plugin.name == "skill-tuner":
        paths.append(plugin / "plugin.json")
    return paths


def version_edits(
    plugin: Path, old: str, new: str, read: Callable[[Path], bytes] = Path.read_bytes
) -> dict[Path, bytes]:
    name = plugin.name
    edits = {plugin / "VERSION": (new + "\n").encode()}
    for path in manifests(plugin):
        edits[path] = bump(read(path), name, old, new)
    if name in NODE_PACKAGES:
        package = plugin / "package.json"
        try:
            edits[package] = bump(read(package), NODE_PACKAGES[name], old, new)
        except ValueError as exc:
            raise ValueError(f"{package.name}: {exc}") from exc
    if name in ("memory-dream", "papercut"):
        project = plugin / "pyproject.toml"
        module = plugin / name.replace("-", "_") / "__init__.py"
        edits[project] = bump_project(read(project), name, old, new)
        edits[module] = bump_module(read(module), old, new)
    if name == "design-rails":
        # Its README runs the tool from this plugin's own release tag. Nothing moved
        # that tag, so the README still offered 0.14.2 after 0.15.0 shipped.
        readme = plugin / "README.md"
        tag = f"#{name}--v{{}}&path:"
        body = read(readme)
        if (pin := tag.format(old).encode()) in body:
            edits[readme] = body.replace(pin, tag.format(new).encode())
    return edits


def listed(root: Path, ref: str, name: str) -> str | None:
    try:
        cards = json.loads(
            git(root, "cat-file", "blob", f"{ref}:{CARD}"), object_pairs_hook=unique
        )["plugins"]
        if not isinstance(cards, list):
            raise TypeError("expected plugin list")
        entries = [p["metadata"]["version"] for p in cards if p["name"] == name]
        if not entries:
            return None
        (current,) = entries
        version(current)
        return str(current)
    except (KeyError, TypeError, ValueError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"cannot establish marketplace version: {exc}") from exc


def highlight_block(
    lines: list[str],
    label: str,
    *,
    allow_legacy_heading: bool = False,
    fragment: bool = False,
) -> tuple[list[str], int]:
    """Return the card's bullets and the insertion point after the last one."""
    headings = []
    fence = ""
    comment = False
    for i, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        # The downstream extractor also sees headings inside code and comments.
        # Refuse those lookalikes rather than validating or carrying the wrong list.
        if re.match(r"^##[ \t]*Highlights", line):
            canonical = re.fullmatch(r"##[ \t]+Highlights(?:[ \t]+#+)?[ \t]*", line)
            # Older release notes could omit the space after ##.
            legacy = allow_legacy_heading and line.rstrip(" \t") == "##Highlights"
            if fence or comment or not (canonical or legacy):
                raise ValueError(f"expected one ## Highlights section in {label}")
            headings.append(i)
        elif not (fence or comment) and re.fullmatch(
            r" {1,3}##[ \t]+Highlights(?:[ \t]+#+)?[ \t]*", line
        ):
            raise ValueError(f"write ## Highlights at the start of the line in {label}")
        if fence:
            closing = re.fullmatch(r" {0,3}(" + fence[0] + r"+)[ \t]*", line)
            if closing and len(closing[1]) >= len(fence):
                fence = ""
        elif not comment and (opening := re.match(r" {0,3}(```+|~~~+)", line)):
            fence = opening[1]
        else:
            # A comment may open after visible text, or reopen on the same line.
            for marker in re.findall(r"<!--|--!?>", line):
                comment = marker == "<!--"
    if fragment and (fence or comment):
        raise ValueError(
            f"unclosed fence or comment would hide the next note after {label}"
        )
    if len(headings) != 1:
        raise ValueError(f"expected one ## Highlights section in {label}")
    bullets = []
    end = headings[0] + 1
    for i in range(end, len(lines)):
        line = lines[i].rstrip("\r\n")
        if line.startswith("## "):
            break
        if not line.strip():
            continue
        match = re.fullmatch(r"[-*•][ \t]+(.+)", line)
        if not match or not match[1].strip() or len(line.splitlines()) != 1:
            raise ValueError(f"expected a single-line bullet in Highlights in {label}")
        bullets.append(match[1].strip())
        end = i + 1
    if not bullets:
        raise ValueError(f"empty Highlights in {label}")
    return bullets, end


def notes_lines(path: Path) -> list[str]:
    if not path.is_file():
        raise ValueError(f"not a Markdown file: {path}")
    return markdown_lines(path, path.read_bytes())


def markdown_lines(path: Path, data: bytes) -> list[str]:
    text = data.decode("utf-8")
    if "\0" in text or "\r" in text.replace("\r\n", ""):
        raise ValueError(f"expected UTF-8 Markdown with LF or CRLF in {path.name}")
    *terminated, tail = text.split("\n")
    return [line + "\n" for line in terminated] + ([tail] if tail else [])


def render(
    folder: Path,
    old: str,
    new: str,
    members: str | None,
    highlights: list[str],
    notes_file: Path | None,
) -> str:
    body = []
    end = 0
    if notes_file is not None:
        body = notes_lines(notes_file)
        lines, end = highlight_block(body, notes_file.name)
    else:
        lines = list(highlights)
    if any(
        not line.strip() or len(line.splitlines()) != 1 or line != line.strip()
        for line in lines
    ):
        raise ValueError("each Highlight must be a single nonempty line")
    pending = []
    if members is not None:
        current, prior, target = version(members), version(old), version(new)
        if current > prior:
            raise ValueError("marketplace is ahead of the plugin version")
        if current < prior and not (folder / f"v{old}.md").is_file():
            raise ValueError("missing previous unreleased notes")
        for path in sorted(folder.glob("v*.md")):
            v = path.stem[1:]
            if VERSION.fullmatch(v) and current < version(v) < target:
                bullets, _ = highlight_block(
                    notes_lines(path), path.name, allow_legacy_heading=True
                )
                pending.extend(bullets)
    distinct = list(dict.fromkeys(lines + pending))
    if notes_file is not None:
        # plugin-ci warns if the card will only show the first three. Keep the
        # entire body and insert only missing bullets before the next section.
        additions = [line for line in distinct if line not in lines]
        if additions:
            last = body[end - 1]
            eol = "\r\n" if last.endswith("\r\n") else "\n"
            if not last.endswith("\n"):
                body[end - 1] += eol
            body[end:end] = [f"- {line}{eol}" for line in additions]
        return "".join(body)
    if len(distinct) > 3:
        raise ValueError(
            "more than three Highlights; review the announcement before preparing a bump"
        )
    return "## Highlights\n" + "".join(f"- {line}\n" for line in distinct)


def verify_source(source: Path, head: str, tag: str) -> None:
    # Verify-only: require both conditions in one local ref transaction. No reservation.
    try:
        git(
            source,
            "update-ref",
            "--stdin",
            data=f"verify HEAD {head}\nverify {tag} {'0' * len(head)}\n".encode(),
        )
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"cannot verify HEAD {head} and absence of tag {tag}") from exc


def manifest_identity(source: Path, ref: str, path: str) -> str:
    data = git(source, "cat-file", "blob", f"{ref}:{path}")
    obj = json.loads(data, object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise TypeError("review malformed plugin manifest")
    for key in ("description", "keywords"):
        obj.pop(key, None)
    return json.dumps(obj, sort_keys=True)


def check_advance(source: Path, prefix: str, base: str, head: str) -> str:
    vf = prefix + "/VERSION"
    if not git(source, "ls-tree", base, "--", vf).startswith(b"100644 blob "):
        raise ValueError("missing, linked or non-regular VERSION at base")
    old = git(source, "cat-file", "blob", f"{base}:{vf}").decode().strip()
    if base == head:
        return old
    changed = git(
        source, "diff", "--no-renames", "--name-only", "-z", base, head, "--", prefix
    )
    paths = changed.decode().split("\0")
    if vf in paths:
        raise ValueError("competing plugin version; choose a fresh base")
    metadata = manifests(Path(prefix))
    for path in filter(None, paths):
        if Path(path) in metadata and manifest_identity(
            source, base, path
        ) == manifest_identity(source, head, path):
            continue
        if path == f"{prefix}/docs/release-notes/v{old}.md":
            prior = git(source, "cat-file", "blob", f"{base}:{path}")
            latest = git(source, "cat-file", "blob", f"{head}:{path}")
            if latest.startswith(prior) and (
                prior.endswith(b"\n") or latest.startswith((b"\n", b"\r\n"), len(prior))
            ):
                continue
        raise ValueError(
            f"review concurrent change to {path!r} and supply a fresh base"
        )
    return old


def commit_candidate(root: Path, parent: str, tree: str) -> str:
    git(
        root,
        "-c",
        "user.name=Local candidate",
        "-c",
        "user.email=candidate@example.invalid",
        "commit",
        "-qm",
        "Check plugin release",
    )
    candidate, actual_tree, actual_parent = oid(
        root, "rev-parse", "HEAD", "HEAD^{tree}", "HEAD^"
    ).splitlines()
    if actual_tree != tree or actual_parent != parent:
        raise ValueError("unexpected candidate tree or parent")
    return candidate


def validate_candidate(
    root: Path, prefix: str, parent: str, tree: str, candidate: str
) -> None:
    marker = f"ok - {Path(prefix).name} bump release notes pass".encode()
    with (
        tempfile.TemporaryFile() as log,
        subprocess.Popen(
            ["bash", CHECK, prefix],
            cwd=root,
            env=ISOLATED_GIT_ENV | {"BASE_SHA": parent},
            stdin=subprocess.DEVNULL,
            stdout=log,
            start_new_session=True,
        ) as check,
    ):
        try:
            check.wait(timeout=600)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            with suppress(ProcessLookupError):
                os.killpg(check.pid, signal.SIGKILL)
            raise
        finally:
            log.seek(0)
            notes_checked = False
            for line in log:
                sys.stderr.buffer.write(line)
                if line.rstrip(b"\r\n") == marker:
                    notes_checked = True
    if check.returncode or not notes_checked:
        raise ValueError("plugin validation failed or skipped release notes")
    if (
        oid(root, "rev-parse", "HEAD") != candidate
        or oid(root, "write-tree") != tree
        or git(root, "diff", "--name-only")
    ):
        raise ValueError("candidate changed during validation")


def require_regular_entries(root: Path, prefix: str) -> None:
    for ancestor in ("plugins", ".claude-plugin", "release", "release/scripts"):
        if (root / ancestor).is_symlink():
            raise ValueError(f"link in candidate path: {ancestor}")
    entries = git(
        root,
        "ls-tree",
        "-r",
        "-z",
        "HEAD",
        "--",
        prefix,
        CARD,
        CHECK,
        "release/scripts/plugin-tag.sh",
        "release/scripts/check-release-notes.sh",
    )
    for entry in entries.split(b"\0"):
        if entry and not entry.startswith((b"100644 blob ", b"100755 blob ")):
            raise ValueError(f"link or unsupported entry: {entry!r}")


def prepare(
    name: str,
    new: str,
    base: str,
    highlights: list[str],
    *,
    bundle: bool,
    notes_file: Path | None,
) -> tuple[str, bytes]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        raise ValueError("invalid plugin name")
    version(new)
    source = Path(
        os.fsdecode(git(Path.cwd(), "rev-parse", "--show-toplevel").removesuffix(b"\n"))
    )
    head = oid(source, "rev-parse", "--verify", "HEAD^{commit}")
    if len(base) != len(head) or not re.fullmatch("[0-9a-f]+", base):
        raise ValueError("base must be a full commit ID")
    try:
        if oid(source, "cat-file", "-t", base) != "commit":
            raise ValueError("base must identify a commit")
        git(source, "merge-base", "--is-ancestor", base, head)
    except subprocess.CalledProcessError as exc:
        raise ValueError("missing or unrelated base commit") from exc
    tag = f"refs/tags/{name}--v{new}"
    verify_source(source, head, tag)
    prefix = f"plugins/{name}"
    old = check_advance(source, prefix, base, head)
    if version(new) <= version(old):
        raise ValueError("new version must advance the version at base")
    objects = git(
        source, "rev-parse", "--path-format=absolute", "--git-path", "objects"
    ).removesuffix(b"\n")
    if b"\n" in objects or b"\r" in objects:
        raise ValueError("unrepresentable Git object directory")
    with tempfile.TemporaryDirectory(prefix="release-candidate-") as tmp:
        root = Path(tmp)
        fmt = oid(source, "rev-parse", "--show-object-format")
        git(root, "init", "--quiet", "--template=", f"--object-format={fmt}")
        (root / ".git/objects/info/alternates").write_bytes(objects + b"\n")
        git(root, "checkout", "--quiet", "--detach", head)
        require_regular_entries(root, prefix)
        plugin = root / prefix
        vf = plugin / "VERSION"
        folder = plugin / "docs/release-notes"
        notes = folder / f"v{new}.md"
        if vf.read_text().strip() != old:
            raise ValueError("competing plugin version; choose a fresh base")
        if notes.exists():
            raise ValueError(f"notes for {new} already exist")
        members = listed(root, head, name)
        if head != base:
            previous = listed(root, base, name)
            if previous is not None and (
                members is None or version(members) < version(previous)
            ):
                raise ValueError("review removed or regressed marketplace listing")
        content = render(folder, old, new, members, highlights, notes_file)
        updates = version_edits(plugin, old, new)
        updates[notes] = content.encode()
        folder.mkdir(exist_ok=True, parents=True)
        for file, data in updates.items():
            with file.open("xb" if file == notes else "wb") as out:
                out.write(data)
        files = {str(p.relative_to(root)): data for p, data in updates.items()}
        git(root, "add", "--", *files)
        if set(
            git(root, "diff", "--cached", "--name-only").decode().splitlines()
        ) != set(files):
            raise ValueError(f"expected exactly {len(files)} release edits for {name}")
        tree = oid(root, "write-tree")
        for path, expected in files.items():
            if (
                git(root, "cat-file", "blob", f"{tree}:{path}") != expected
                or (root / path).read_bytes() != expected
            ):
                raise ValueError(f"unexpected candidate bytes for {path}")
        candidate = commit_candidate(root, head, tree)
        checked = f"checked parent={head} tree={tree}"
        # Freeze the handoff before running plugin code. Detached HEAD names the
        # only new commit; the receiver must already have its checked parent.
        if bundle:
            payload = git(root, "bundle", "create", "-", f"{head}..HEAD")
            checked += f" commit={candidate}"
        else:
            payload = git(
                root,
                "diff",
                "--full-index",
                "--binary",
                "--no-ext-diff",
                "--no-textconv",
                head,
                candidate,
            )
        validate_candidate(root, prefix, head, tree, candidate)
    verify_source(source, head, tag)
    return checked, payload


@contextmanager
def private_directory(path: Path) -> Iterator[int]:
    """Pin the caller's existing directory without following links in its path."""
    if not sys.platform.startswith("linux") or not hasattr(os, "O_TMPFILE"):
        raise ValueError("--output-dir requires Linux O_TMPFILE support")
    if ".." in path.parts or str(path).splitlines() != [str(path)]:
        raise ValueError("expected an output directory without '..' or line breaks")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH
    fd = os.open(path.anchor or ".", flags)
    try:
        for part in path.parts[int(path.is_absolute()) :]:
            parent, fd = fd, os.open(part, flags, dir_fd=fd)
            os.close(parent)
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError(
                "output directory must be private and owned by you (mode 0700)"
            )
        yield fd
    finally:
        os.close(fd)


def save_patch(directory: Path, fd: int, tag: str, checked: str, patch: bytes) -> Path:
    return save_output(
        directory, fd, tag + ".patch", checked.encode("ascii") + b"\n\n", patch
    )


def save_output(directory: Path, fd: int, name: str, *parts: bytes) -> Path:
    # No temporary name to leak on interruption. The link is the only operation
    # that makes the bytes visible and it never replaces an existing entry.
    tmp = os.open(".", os.O_TMPFILE | os.O_WRONLY, 0o600, dir_fd=fd)
    with os.fdopen(tmp, "wb") as out:
        out.writelines(parts)
        out.flush()
        os.fchmod(tmp, 0o600)
        os.fsync(tmp)
        with private_directory(directory) as current:
            if not os.path.samestat(os.fstat(fd), os.fstat(current)):
                raise ValueError("output directory changed during validation")
        try:
            os.link(f"/proc/self/fd/{tmp}", name, dst_dir_fd=fd, follow_symlinks=True)
        except FileExistsError as exc:
            raise ValueError(f"output already exists: {directory / name}") from exc
        # A concurrent replacement of the directory cannot redirect the link,
        # but it can make the printable path name a different writer's file.
        try:
            with private_directory(directory) as current:
                linked = os.stat(name, dir_fd=current, follow_symlinks=False)
                if not os.path.samestat(os.fstat(tmp), linked) or not os.path.samestat(
                    os.fstat(fd), os.fstat(current)
                ):
                    raise ValueError("published path changed")
        except (OSError, ValueError) as exc:
            raise PublicationUncertain(
                f"output linked but cannot verify {directory / name}: {exc}"
            ) from exc
    return directory / name


class PublicationUncertain(Exception):
    """The file exists but its path cannot safely be reported as a success."""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin")
    parser.add_argument("version")
    parser.add_argument(
        "--base",
        "--b",
        required=True,
        help="full commit ID read before preparing this change",
    )
    notes = parser.add_mutually_exclusive_group(required=True)
    notes.add_argument(
        "--highlight",
        action="append",
        help="one new customer-facing sentence; repeat for another",
    )
    notes.add_argument(
        "--notes-file",
        type=Path,
        metavar="PATH",
        help="UTF-8 editorial Markdown with one ## Highlights section",
    )
    parser.add_argument(
        "--output-dir",
        metavar="DIR",
        help="save a new PLUGIN--vVERSION.patch with checked parent and tree in an existing private directory; print its path instead of the patch",
    )
    parser.add_argument(
        "--bundle",
        action="store_true",
        help="save the checked commit as an incremental .bundle instead of a patch (requires --output-dir)",
    )
    args = parser.parse_args()
    if args.bundle and args.output_dir is None:
        parser.error("--bundle requires --output-dir")
    if args.output_dir == "":
        parser.error("--output-dir requires a nonempty directory name")
    directory = Path(args.output_dir) if args.output_dir is not None else None
    try:
        with private_directory(directory) if directory else nullcontext() as fd:
            checked, payload = prepare(
                args.plugin,
                args.version,
                args.base,
                args.highlight or [],
                bundle=args.bundle,
                notes_file=args.notes_file,
            )
            if directory is not None and fd is not None:
                tag = f"{args.plugin}--v{args.version}"
                if args.bundle:
                    saved = save_output(directory, fd, tag + ".bundle", payload)
                else:
                    saved = save_patch(directory, fd, tag, checked, payload)
                payload = os.fsencode(saved) + b"\n"
    except PublicationUncertain as exc:
        print(exc, file=sys.stderr)
        return 1
    except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print(f"no candidate: {exc}", file=sys.stderr)
        return 1
    print(checked, file=sys.stderr)
    sys.stdout.buffer.write(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
