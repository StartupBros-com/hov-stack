"""Fallback for claude-env.sh: submit its same scope request without a session bus."""

import sys


def main(socket, unit, pid, *properties):
    from gi.repository import Gio, GLib

    # Peer mode: unlike a bus client, do not send org.freedesktop.DBus.Hello.
    connection = Gio.DBusConnection.new_for_address_sync(
        "unix:path=" + Gio.dbus_address_escape_value(socket),
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT, None, None,
    )
    props = [("PIDs", GLib.Variant("au", [int(pid)]))]
    # The caller supplies the very same property triples as on its busctl path.
    for i in range(0, len(properties), 3):
        name, kind, value = properties[i:i + 3]
        props.append((name, GLib.Variant(kind, int(value) if kind == "t" else value)))
    connection.call_sync(
        None, "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
        "StartTransientUnit", GLib.Variant("(ssa(sv)a(sa(sv)))", (unit, "fail", props, [])),
        GLib.VariantType.new("(o)"), Gio.DBusCallFlags.NONE, 900, None,
    )


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as exc:  # Report a missing optional binding or a failed manager call.
        sys.exit(str(exc))
