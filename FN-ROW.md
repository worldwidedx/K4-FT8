# Shared Fn row

The installed KUI uses `QT_PLUGIN_PATH=/opt/k4-fn-row/plugins` and
`QT_QPA_GENERIC_PLUGINS=k4fnrow`. It loads the row host even if no app is
installed. When Fn opens, the host moves the seven factory buttons up,
reserves the same panadapter height as the BAND tray and aligns the custom
buttons below the factory keys. With zero apps the extra row is blank.

## Register an app

Place each registration under `/opt/k4-fn-row/apps.d/`. For example,
`10-ft8.app` contains one ASCII line ending in a single LF.

```text
/opt/k4-ft8/plugins/generic/libk4ft8.so k4ft8
```

Use two digits, a hyphen, a lowercase alphanumeric slug with optional
internal hyphens, and the suffix `.app`. The host scans entries in filename
order at startup. The path must be `/opt/k4-<slug>/plugins/generic/lib<key>.so`,
followed by one space and the same key. Keys start with `k4` and use
lowercase letters, digits or underscores. The host skips malformed entries,
unsupported plug-ins and duplicate keys. It accepts up to seven unique apps.
The app library, registration file and directories down from `/opt` must
be owned by root, with no group or other write permission and no symlinks.
Both files must be regular files with one link.

## Button API

The host loads the library with `QPluginLoader`. Its generic plug-in class
must implement [K4FnApp](fnapp.h), declare `Q_INTERFACES(K4FnApp)` and set
`"K4FnApp": 1` and `"Keys": ["<key>"]` in the plug-in metadata. See the
[minimal example](test/exampleapp.cpp) and [metadata](test/exampleapp.json).

For each display the host calls `createButton(fn, row, factoryKey, slot)`.
Return a new child widget of `row` or return null to decline the slot.
Slots are zero-based. The factory key is a size and style reference. The
host controls button geometry and the tray. Each app handles its own input
and pages. Removing an app requires removing its registration and library,
then restarting both displays. Leave the row host in place for remaining apps.

The installed system loads only the host key `k4fnrow`. The host loads
`k4ft8` from the registration. Loading both keys directly can duplicate
the row. See the [build notes](BUILDING.md) for the production targets.
