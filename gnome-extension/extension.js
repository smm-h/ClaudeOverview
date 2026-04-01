import Gio from 'gi://Gio';
import Meta from 'gi://Meta';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

// D-Bus interface XML. Methods match what gnome.py expects:
//   List()                        -> s (JSON array of window objects)
//   Activate(windowId: u)         -> void
//   MoveResize(windowId: u, x: i, y: i, w: i, h: i) -> void
const IFACE_XML = `
<node>
  <interface name="org.gnome.Shell.Extensions.ClaudeOverview">
    <method name="List">
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="Activate">
      <arg type="u" name="windowId" direction="in"/>
    </method>
    <method name="MoveResize">
      <arg type="u" name="windowId" direction="in"/>
      <arg type="i" name="x" direction="in"/>
      <arg type="i" name="y" direction="in"/>
      <arg type="i" name="w" direction="in"/>
      <arg type="i" name="h" direction="in"/>
    </method>
    <method name="Close">
      <arg type="u" name="windowId" direction="in"/>
    </method>
  </interface>
</node>`;

/**
 * Find a Meta.Window by its stable sequence number.
 * Returns null if no matching normal window is found.
 */
function _findWindowById(id) {
    for (const actor of global.get_window_actors()) {
        const win = actor.get_meta_window();
        if (win && win.get_stable_sequence() === id)
            return win;
    }
    return null;
}

/**
 * D-Bus method handler object. Each property is a method name from the
 * interface XML, invoked by Gio.DBusExportedObject.wrapJSObject.
 */
const DbusHandler = {
    List() {
        const windows = [];
        for (const actor of global.get_window_actors()) {
            const win = actor.get_meta_window();
            if (!win || win.get_window_type() !== Meta.WindowType.NORMAL)
                continue;

            const rect = win.get_frame_rect();
            windows.push({
                id: win.get_stable_sequence(),
                pid: win.get_pid(),
                title: win.get_title() || '',
                wm_class: win.get_wm_class() || '',
                x: rect.x,
                y: rect.y,
                width: rect.width,
                height: rect.height,
                focus: win.has_focus(),
            });
        }
        return JSON.stringify(windows);
    },

    Activate(windowId) {
        const win = _findWindowById(windowId);
        if (!win) {
            console.warn(`[ClaudeOverview] Activate: window ${windowId} not found`);
            return;
        }
        win.activate(global.get_current_time());
    },

    MoveResize(windowId, x, y, w, h) {
        const win = _findWindowById(windowId);
        if (!win) {
            console.warn(`[ClaudeOverview] MoveResize: window ${windowId} not found`);
            return;
        }

        // Unmaximize before resizing (API changed in GNOME 49)
        if (win.maximizedHorizontally || win.maximizedVertically) {
            if (typeof win.set_unmaximize_flags === 'function') {
                // GNOME 49+: unmaximize() takes no flags
                win.set_unmaximize_flags(Meta.MaximizeFlags.BOTH);
                win.unmaximize();
            } else {
                // GNOME 45-48: flags passed directly
                win.unmaximize(Meta.MaximizeFlags.BOTH);
            }
        }

        win.move_resize_frame(false, x, y, w, h);
    },

    Close(windowId) {
        const win = _findWindowById(windowId);
        if (!win) {
            console.warn(`[ClaudeOverview] Close: window ${windowId} not found`);
            return;
        }
        win.delete(global.get_current_time());
    },
};

const OBJECT_PATH = '/org/gnome/Shell/Extensions/ClaudeOverview';

export default class ClaudeOverviewExtension extends Extension {
    enable() {
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE_XML, DbusHandler);
        this._dbus.export(Gio.DBus.session, OBJECT_PATH);
        console.log('[ClaudeOverview] D-Bus interface exported');
    }

    disable() {
        if (this._dbus) {
            this._dbus.unexport();
            this._dbus = null;
        }
        console.log('[ClaudeOverview] D-Bus interface unexported');
    }
}
