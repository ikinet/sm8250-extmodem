import GObject from 'gi://GObject';
import GLib from 'gi://GLib';
import St from 'gi://St';
import Clutter from 'gi://Clutter';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

// The modem is a plain wired interface now (lmi-modemd brings the PDP up and
// hands the address to NetworkManager), so there is no "mobile network" of its
// own and no ModemManager in the loop.  Everything below comes from one file:
//
//   /run/lmi-modem/status.json  -- lmi-modemd's view of the link
//
// with AT+CSQ as the only fallback for the signal number.  Control is delegated
// to lmi-data, the same CLI the settings page uses, so a single owner drives
// the call and the two UIs cannot fight.
const SIGNAL_FILE = '/run/lmi-sms.signal';
const STATUS_FILE = '/run/lmi-modem/status.json';
const LMI_DATA = '/usr/local/bin/lmi-data';

const CSQ_MAX = 31;

// RSRP has no fixed 0-100 mapping; -140 dBm is dead, -80 dBm is excellent.
// Same line as lmi-modemd's signal_pct(), so a percentage shown anywhere else
// agrees with what the label prints here.
function rsrpToBars(rsrp) {
    return (rsrp + 140) / 15;
}

const MobileDataIndicator = GObject.registerClass(
class MobileDataIndicator extends PanelMenu.Button {
    _init() {
        super._init(0.0, 'Mobile Data', false);

        this._box = new St.BoxLayout({
            style_class: 'panel-status-indicators-box',
            y_align: Clutter.ActorAlign.CENTER,
            style: 'spacing: 4px;',
        });
        this._icon = new St.Icon({
            style_class: 'system-status-icon',
            icon_name: 'network-wired-offline-symbolic',
        });
        this._label = new St.Label({
            style_class: 'panel-status-menu-box',
            text: '',
            y_align: Clutter.ActorAlign.CENTER,
            style: 'font-feature-settings: "tnum";',
        });
        this._box.add_child(this._icon);
        this._box.add_child(this._label);
        this.add_child(this._box);

        this._csq = -1;
        this._link = {state: 'off', enabled: false, ip: null};

        // Menu: state line + reconnect.  No on/off: the modem is a wired
        // interface now, so it follows the link like any other NIC.
        this._stateItem = new PopupMenu.PopupMenuItem('状态：未知', {reactive: false});
        this.menu.addMenuItem(this._stateItem);
        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        this._reconnectItem = new PopupMenu.PopupMenuItem('重新连接');
        this._reconnectItem.connect('activate', () => this._lmiData('reconnect'));
        this.menu.addMenuItem(this._reconnectItem);

        this._timeout = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 10,
            () => {
                this._refresh();
                return GLib.SOURCE_CONTINUE;
            });
        this._refresh();
    }

    _readCsq() {
        try {
            const [ok, data] = GLib.file_get_contents(SIGNAL_FILE);
            if (!ok)
                return;
            const rssi = parseInt(new TextDecoder().decode(data).trim().split(/\s+/)[0], 10);
            this._csq = (rssi >= 0 && rssi <= CSQ_MAX) ? rssi : -1;
        } catch (e) {
            this._csq = -1;
        }
    }

    _readLink() {
        try {
            const [ok, data] = GLib.file_get_contents(STATUS_FILE);
            if (!ok)
                return;
            const st = JSON.parse(new TextDecoder().decode(data));
            if (st && st.state) {
                this._link = st;
                return;
            }
        } catch (e) {
        }
        this._link = {state: 'off', enabled: false, ip: null};
    }

    _lmiData(cmd) {
        try {
            GLib.spawn_command_line_async(`${LMI_DATA} ${cmd}`);
        } catch (e) {
            Main.notify('Mobile Data', `无法执行 lmi-data：${e.message}`);
        }
        GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1500, () => {
            this._refresh();
            return GLib.SOURCE_REMOVE;
        });
    }

    // 5G / 4G from the serving RAT that lmi-modemd records next to the band.
    _techText() {
        const rat = this._link && this._link.bandRat;
        if (rat === 'nr')
            return '5G';
        if (rat === 'lte')
            return '4G';
        return '';
    }

    _refresh() {
        this._readCsq();
        this._readLink();

        // Signal sources, best first.  status.json carries the QMI NAS values
        // the daemon samples every 20 s; AT+CSQ is only a fallback because this
        // firmware answers 99 99 ("unknown") whenever it does not feel like it.
        let bars = 0;
        let signalText = '';
        const pct = (this._link && typeof this._link.signal === 'number')
            ? this._link.signal : -1;
        const rsrp = (this._link && typeof this._link.rsrp === 'number')
            ? this._link.rsrp : 0;
        if (rsrp < 0) {
            bars = rsrpToBars(rsrp);
            signalText = `${rsrp} dBm`;
        } else if (pct >= 0) {
            bars = pct / 25;
            signalText = `${pct}%`;
        } else if (this._csq >= 0 && this._csq !== 99) {
            bars = (this._csq + 1) / 8;
            signalText = `${this._csq}/${CSQ_MAX}`;
        } else {
            this._icon.icon_name = 'network-wired-offline-symbolic';
            this._label.text = '—';
            this._updateMenu();
            return;
        }

        const idx = Math.max(0, Math.min(4, Math.floor(bars)));
        const names = ['none', 'weak', 'ok', 'good', 'excellent'];
        this._icon.icon_name = `network-cellular-signal-${names[idx]}-symbolic`;
        const connected = this._link.state === 'up';
        this._icon.opacity = connected ? 255 : 140;

        // Bar text: tech + band + the number itself.  Showing the serving band
        // makes it obvious which cell the modem is really on, which is the
        // first thing you want when a band lock is in play.
        let text = this._techText();
        const bandText = this._bandText();
        if (bandText)
            text = text ? `${text} ${bandText}` : bandText;
        if (signalText)
            text = text ? `${text} ${signalText}` : signalText;
        if (this._link.state !== 'up')
            text += '·';
        this._label.text = text;

        // Visible in `journalctl --user -t gnome-shell` / the session log, the
        // only way to confirm the panel label without a screenshot on Wayland.
        if (text !== this._lastText) {
            this._lastText = text;
            log(`mobile-data: panel "${text}" (rsrp=${rsrp} pct=${pct} `
                + `csq=${this._csq} state=${this._link.state})`);
        }

        this._updateMenu();
    }

    // Serving band from status.json: {band: 41, bandRat: 'nr'}.
    // Empty when the link is down or the modem has not reported one yet --
    // the label must not turn into "B0" or "n0" in that case.
    _bandText() {
        const band = this._link && this._link.band;
        if (!band || this._link.state !== 'up')
            return '';
        return (this._link.bandRat === 'nr')
            ? `n${band}` : `B${band}`;
    }

    _updateMenu() {
        const st = this._link.state;
        const map = {
            off: '关闭',
            starting: '正在连接',
            up: '已连接',
            reconnecting: '正在重连',
            error: '错误',
        };
        let line = `状态：${map[st] || st}`;
        const tech = this._techText();
        if (tech)
            line += ` · ${tech}`;
        const bandText = this._bandText();
        if (bandText)
            line += ` · ${bandText}`;
        if (typeof this._link.rsrp === 'number' && this._link.rsrp < 0)
            line += ` · ${this._link.rsrp} dBm`;
        if (this._link.ip)
            line += ` · ${this._link.ip}`;
        this._stateItem.label.text = line;
        this._reconnectItem.setSensitive(st !== 'off');
    }

    destroy() {
        if (this._timeout) {
            GLib.source_remove(this._timeout);
            this._timeout = 0;
        }
        super.destroy();
    }
});

export default class MobileDataExtension extends Extension {
    enable() {
        this._indicator = new MobileDataIndicator();
        Main.panel.addToStatusArea('mobile-data', this._indicator, 0, 'right');
    }

    disable() {
        if (this._indicator) {
            this._indicator.destroy();
            this._indicator = null;
        }
    }
}
