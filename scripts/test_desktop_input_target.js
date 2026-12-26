import Gtk from 'gi://Gtk?version=4.0';
import Gdk from 'gi://Gdk?version=4.0';
import GLib from 'gi://GLib';

const app = new Gtk.Application({application_id: 'org.example.Vox2aiInputTest'});
app.connect('activate', () => {
    const window = new Gtk.ApplicationWindow({application: app, title: 'Disposable input target'});
    const overlay = new Gtk.Overlay();
    const button = new Gtk.Button({
        label: 'Focus test entry',
        halign: Gtk.Align.CENTER,
        valign: Gtk.Align.CENTER,
    });
    const entry = new Gtk.Entry({
        halign: Gtk.Align.CENTER,
        valign: Gtk.Align.END,
        margin_bottom: 100,
        sensitive: false,
    });
    const scroll = new Gtk.EventControllerScroll({flags: Gtk.EventControllerScrollFlags.VERTICAL});
    scroll.connect('scroll', (_controller, dx, dy) => {
        print(`TARGET scroll ${dx} ${dy}`);
        return true;
    });
    overlay.add_controller(scroll);
    overlay.set_child(button);
    overlay.add_overlay(entry);
    window.set_child(overlay);
    button.connect('clicked', () => {
        print('TARGET clicked');
        entry.sensitive = true;
        entry.grab_focus();
    });
    entry.connect('activate', () => print(`TARGET submitted ${entry.text}`));
    window.add_tick_callback(() => {
        if (window.get_width() !== 1280 || window.get_height() !== 800)
            return true;
        print('TARGET ready');
        return false;
    });
    let pointerReady = false;
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 50, () => {
        const seat = window.get_display().get_default_seat();
        const capabilities = seat.get_capabilities();
        if (!pointerReady && (capabilities & Gdk.SeatCapabilities.POINTER)) {
            pointerReady = true;
            print('TARGET pointer bound');
        }
        if ((capabilities & Gdk.SeatCapabilities.KEYBOARD) && window.is_active) {
            print('TARGET keyboard focused');
            return GLib.SOURCE_REMOVE;
        }
        return GLib.SOURCE_CONTINUE;
    });
    window.fullscreen_on_monitor(Gdk.Display.get_default().get_monitors().get_item(0));
    window.present();
});
app.run([]);
