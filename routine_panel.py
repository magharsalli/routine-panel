"""Routine panel: an always-on-top Google Calendar panel with spoken reminders, for Windows.

One process (start it at logon with pythonw, e.g. from Task Scheduler):
- worker thread: refreshes events every 10 min and reads each event of one chosen calendar out loud
  at its start time (Windows SAPI voice). Events starting within 3 min are read as one sentence.
- Tk panel: frameless, always on top, semi-transparent (opaque on hover), bottom-right of the
  primary screen, collapsible to one line. Shows the current event + countdown, the next event, the
  rest of the day (chosen calendar + main calendar), and the last spoken message. Click an event =
  details. Right-click = menu (say now, mute, opacity, position, refresh, quit). Hidden while
  another app is full screen (videos, games).
Single instance via a localhost lock port. Settings: config.json (see config.example.json).
"""
import sys, os, time, re, json, math, html, socket, argparse, subprocess, threading, webbrowser, ctypes
import datetime as dt
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULTS = {
    "calendar_name": "Routine",          # calendar whose events are shown AND spoken
    "show_primary": True,                # also show (not speak) timed events of your main calendar
    "timezone": "",                      # IANA name, e.g. "America/New_York"; empty = Windows local time
    "title_prefix": "[R]",               # optional tag at the start of titles, hidden on screen and in speech
    "rain_mark": "\u2614",               # titles starting with this get "rain expected, take an umbrella"
    "voice": "Microsoft Zira Desktop",   # any installed SAPI voice (Settings > Time & language > Speech)
    "rate": 0,                           # speech rate, -10..10
    "group_minutes": 3,                  # events starting within N minutes are read as one sentence
    "refresh_seconds": 600,
    "mute_until_hour": 7,                # "Mute until tomorrow" ends at this hour
    "lock_port": 47613,                  # single-instance lock (localhost)
    "token_file": "token.json",          # relative paths are resolved next to the config file
    "client_secret_file": "client_secret.json",
    "save_refreshed_token": True,
}
CONF = dict(DEFAULTS)
DATA_DIR = HERE
LOG = os.path.join(HERE, 'routine_panel.log')
CFG = os.path.join(HERE, 'routine_panel_state.json')
SCOPES = ['https://www.googleapis.com/auth/calendar.readonly']


def load_config(path):
    """Read config.json (if any) and set the data directory (log, panel state, token) next to it."""
    global DATA_DIR, LOG, CFG
    if path and os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            CONF.update({k: v for k, v in json.load(f).items() if not k.startswith('_')})
    DATA_DIR = os.path.dirname(os.path.abspath(path)) if path else HERE
    LOG = os.path.join(DATA_DIR, 'routine_panel.log')
    CFG = os.path.join(DATA_DIR, 'routine_panel_state.json')


def data_path(p):
    return p if os.path.isabs(p) else os.path.join(DATA_DIR, p)


def now_in(tz):
    return dt.datetime.now(tz) if tz else dt.datetime.now().astimezone()


def build_calendar():
    """Google Calendar API client from an authorized-user token; first run opens the browser to sign in."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    token = data_path(CONF['token_file'])
    creds = Credentials.from_authorized_user_file(token) if os.path.exists(token) else None
    if creds and not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        if CONF['save_refreshed_token']:
            with open(token, 'w', encoding='utf-8') as f:
                f.write(creds.to_json())
    if not creds or not creds.valid:
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow = InstalledAppFlow.from_client_secrets_file(data_path(CONF['client_secret_file']), SCOPES)
        creds = flow.run_local_server(port=0)
        with open(token, 'w', encoding='utf-8') as f:
            f.write(creds.to_json())
    return build('calendar', 'v3', credentials=creds, cache_discovery=False)


def log(m):
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(f'{dt.datetime.now():%Y-%m-%d %H:%M:%S} {m}\n')
    except Exception:
        pass


def say(text):
    t = text.replace("'", "''")
    ps = (f"Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"try {{$s.SelectVoice('{CONF['voice']}')}} catch {{}}; $s.Rate={int(CONF['rate'])}; $s.Volume=100; "
          f"$s.Speak('{t}')")
    try:
        subprocess.run(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', ps],
                       creationflags=0x08000000, timeout=120)
    except Exception as ex:
        log(f'say ERROR {ex!r}')


def say_async(text):
    threading.Thread(target=say, args=(text,), daemon=True).start()


def is_rain(title):
    return bool(CONF['rain_mark']) and title.startswith(CONF['rain_mark'])


def strip_tags(title):
    """Drop the rain mark and the title prefix (e.g. '[R] ') from a title."""
    t = title
    if is_rain(t):
        t = t[len(CONF['rain_mark']):].lstrip()
    p = CONF['title_prefix']
    if p and t.startswith(p):
        t = t[len(p):].lstrip()
    return t


def clean(title):
    """Title -> speakable text."""
    t = strip_tags(title)
    t = re.sub(r'\((\d+)\s*min[^)]*\)', r'\1 minutes', t)
    t = re.sub(r'\(\d+\s*h(\s*\d+)?\)', '', t)
    t = re.sub(r'\(([^)]*)\)', r'\1', t)
    t = t.replace('+', 'and').replace('≤', 'under ').replace('/', ' and ').replace('&', 'and')
    t = re.sub(r'(\d+)[- ]min\b', r'\1 minutes', t)
    return re.sub(r'\s+', ' ', t).strip(' ,')


def disp(e):
    """Title -> display text (drops the [R] flag, keeps the rain mark)."""
    t = strip_tags(e['title'])
    if is_rain(e['title']):
        t = CONF['rain_mark'] + ' ' + t
    return ('📅 ' + t) if e['kind'] == 'p' else t


def strip_desc(d):
    d = re.sub(r'(?i)<br\s*/?>|</p>|</li>', '\n', d or '')
    d = html.unescape(re.sub(r'<[^>]+>', '', d)).strip()
    return re.sub(r'\n\s*(#[\w-]+[ \t]*)+$', '', d).strip()  # drop a trailing line of #hashtags


def hhmm(d):
    return d.strftime('%H:%M').lstrip('0') if d.hour else d.strftime('%H:%M')


def mins_txt(m):
    return f'{m // 60} h {m % 60:02d}' if m >= 60 else f'{m} min'


def phrase(group):
    parts = []
    for e in group:
        p = clean(e['title'])
        dur = (e['en'] - e['s']).total_seconds() / 60
        if dur >= 20 and 'Sleep' not in e['title']:
            p += f', until {hhmm(e["en"])}'
        if is_rain(e['title']):
            p += ', rain expected, take an umbrella'
        parts.append(p)
    return 'Now: ' + '. Then: '.join(parts) + '.'


# ---------------------------------------------------------------- Windows helpers
u32 = ctypes.windll.user32


class MONITORINFO(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT),
                ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD)]


u32.GetForegroundWindow.restype = wintypes.HWND
u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
u32.MonitorFromWindow.restype = wintypes.HMONITOR
u32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
u32.MonitorFromPoint.restype = wintypes.HMONITOR
u32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
u32.FindWindowW.restype = wintypes.HWND
u32.IsWindowVisible.argtypes = [wintypes.HWND]


def menu_open():
    """True while a native popup menu (window class #32768) is on screen."""
    h = u32.FindWindowW('#32768', None)
    return bool(h) and bool(u32.IsWindowVisible(h))


def set_dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            u32.SetProcessDPIAware()
        except Exception:
            pass


def work_area():
    r = wintypes.RECT()
    u32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA, primary monitor
    return r.left, r.top, r.right, r.bottom


def fullscreen_other(px, py):
    """True if another app's window covers the whole monitor the panel is on (video, game)."""
    h = u32.GetForegroundWindow()
    if not h:
        return False
    pid = wintypes.DWORD()
    u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    if pid.value == os.getpid():
        return False
    buf = ctypes.create_unicode_buffer(64)
    u32.GetClassNameW(h, buf, 64)
    if buf.value in ('Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'):
        return False
    mon = u32.MonitorFromWindow(h, 2)
    if mon != u32.MonitorFromPoint(wintypes.POINT(px, py), 2):
        return False
    r = wintypes.RECT()
    u32.GetWindowRect(h, ctypes.byref(r))
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    u32.GetMonitorInfoW(mon, ctypes.byref(mi))
    m = mi.rcMonitor
    return (r.left, r.top, r.right, r.bottom) == (m.left, m.top, m.right, m.bottom)


# ---------------------------------------------------------------- calendar + voice worker
class Worker(threading.Thread):
    def __init__(self, tz, speak=True):
        super().__init__(daemon=True)
        self.tz, self.speak = tz, speak
        self.events, self.version = [], 0
        self.last_text, self.last_time = '', None
        self.muted_until = None
        self.flash_until = 0
        self.status = 'connecting to Google Calendar…'
        self.force = threading.Event()

    def fetch(self, cal, rid):
        now = now_in(self.tz)
        t0 = now - dt.timedelta(minutes=2)
        t1 = max(now.replace(hour=23, minute=59, second=59), now + dt.timedelta(hours=10))
        out = []
        for cid, kind in [(rid, 'r')] + ([('primary', 'p')] if CONF['show_primary'] else []):
            tok = None
            while True:
                r = cal.events().list(calendarId=cid, singleEvents=True, orderBy='startTime', timeMin=t0.isoformat(),
                                      timeMax=t1.isoformat(), pageToken=tok, maxResults=250).execute()
                for e in r.get('items', []):
                    if 'dateTime' not in e.get('start', {}):
                        continue
                    if any(a.get('self') and a.get('responseStatus') == 'declined' for a in e.get('attendees', [])):
                        continue
                    out.append(dict(s=dt.datetime.fromisoformat(e['start']['dateTime']).astimezone(self.tz),
                                    en=dt.datetime.fromisoformat(e['end']['dateTime']).astimezone(self.tz),
                                    title=e.get('summary', '(no title)'), id=e['id'], kind=kind,
                                    desc=e.get('description', ''), link=e.get('htmlLink', '')))
                tok = r.get('nextPageToken')
                if not tok:
                    break
        out.sort(key=lambda e: (e['s'], e['en']))
        return out

    def refresh(self):
        """Fetch events when due. A failure never blocks speech: the events already loaded stay in use."""
        now = now_in(self.tz)
        forced = self.force.is_set()
        self.force.clear()   # always consumed, so a manual refresh during an outage gives exactly one attempt
        due = time.time() - self.last_fetch > CONF['refresh_seconds'] or self.day != now.date()
        if not forced and (not due or time.time() < self.retry_at):
            return
        try:
            if self.cal is None:
                self.cal = build_calendar()
                names = {c['summary']: c['id'] for c in self.cal.calendarList().list().execute()['items']}
                if CONF['calendar_name'] not in names:
                    raise RuntimeError(f"calendar {CONF['calendar_name']!r} not found; available: {sorted(names)}")
                self.rid = names[CONF['calendar_name']]
            self.events = self.fetch(self.cal, self.rid)
            self.version += 1
            if self.fails:
                log(f'recovered after {self.fails} failed attempt(s)')
            self.last_fetch, self.day, self.status = time.time(), now.date(), ''
            self.fails, self.retry_at, self.last_error = 0, 0, ''
        except Exception as ex:
            self.cal = None
            self.fails += 1
            expired = 'invalid_grant' in str(ex)
            wait = 600 if expired else min(600, 30 * 2 ** min(self.fails - 1, 5))
            self.retry_at = time.time() + wait
            self.status = ('Google sign-in expired: sign in again' if expired else 'offline, retrying…')
            if repr(ex) != self.last_error:   # log each distinct error once, not every attempt
                self.last_error = repr(ex)
                log(f'ERROR {ex!r} (next attempt in {wait} s)')

    def run(self):
        self.cal = self.rid = self.day = None
        self.last_fetch, self.retry_at, self.fails, self.last_error = 0, 0, 0, ''
        spoken = set()
        while True:
            self.refresh()
            try:
                now = now_in(self.tz)
                key = lambda e: e['id'] + e['s'].isoformat()
                rs = [e for e in self.events if e['kind'] == 'r' and key(e) not in spoken]
                due = [e for e in rs if dt.timedelta(0) <= now - e['s'] < dt.timedelta(minutes=2)]
                if due:
                    first = min(e['s'] for e in due)
                    group = [e for e in rs if first <= e['s'] <= first + dt.timedelta(minutes=CONF['group_minutes'])
                             and e['s'] <= now + dt.timedelta(minutes=CONF['group_minutes'])]
                    for e in group:
                        spoken.add(key(e))
                    text = phrase(group)
                    self.last_text, self.last_time, self.flash_until = text, now, time.time() + 20
                    muted = self.muted_until is not None and now < self.muted_until
                    log(('muted: ' if muted or not self.speak else 'say: ') + text)
                    if self.speak and not muted:
                        say(text)
                if len(spoken) > 500:
                    spoken = set(list(spoken)[-200:])
            except Exception as ex:
                log(f'voice ERROR {ex!r}')
            self.force.wait(20)


# ---------------------------------------------------------------- panel
DEFAULT_CFG = {'collapsed': False, 'alpha': 0.9, 'anchor': None}


def load_cfg():
    try:
        with open(CFG, encoding='utf-8') as f:
            return {**DEFAULT_CFG, **json.load(f)}
    except Exception:
        return dict(DEFAULT_CFG)


def save_cfg(c):
    try:
        with open(CFG, 'w', encoding='utf-8') as f:
            json.dump(c, f)
    except Exception:
        pass


class Panel:
    BG, BG2, FG, MUTED = '#1c1d22', '#2b2d36', '#ececf1', '#9a9ca8'
    ACC, RAIN, PRI, WARN, FLASH = '#7aa2f7', '#6cb6ff', '#e0af68', '#f7768e', '#2d3a5e'

    def __init__(self, worker, tz):
        import tkinter as tk
        from tkinter import font as tkfont
        self.tk, self.w, self.tz = tk, worker, tz
        self.cfg = load_cfg()
        r = self.root = tk.Tk()
        r.withdraw()  # shown once placed bottom-right (avoids a flash at the top-left corner)
        r.report_callback_exception = lambda *a: log(f'panel callback ERROR {a[1]!r}')
        r.title('Routine')
        r.overrideredirect(True)
        r.attributes('-topmost', True)
        r.attributes('-alpha', self.cfg['alpha'])
        r.configure(bg=self.BG)
        self._alpha = self.cfg['alpha']
        self.sc = r.winfo_fpixels('1i') / 96.0
        S = self.S = lambda v: int(round(v * self.sc))
        self.W, self.M, self.P = S(360), S(12), S(12)
        F = lambda size, weight='normal', fam='Segoe UI': tkfont.Font(root=r, family=fam, size=size, weight=weight)
        self.f_big, self.f_norm, self.f_bold = F(12, 'bold'), F(9), F(9, 'bold')
        self.f_small, self.f_btn = F(8), F(11, fam='Segoe UI Symbol')
        self.cur_main = self.cur_next = None
        self._sig, self._h, self.pop, self.hidden = None, None, None, False
        self.menu_busy = False

        c = self.c = tk.Frame(r, bg=self.BG, highlightthickness=1, highlightbackground=self.BG2)
        c.pack(fill='both', expand=True)
        # header: buttons are packed first so the summary text never pushes them out
        h = self.hdr = tk.Frame(c, bg=self.BG)
        h.pack(fill='x', padx=(self.P, S(6)), pady=(S(5), S(3)))
        self.b_col = self._btn(h, '▾', self.toggle_collapse)
        self.b_mute = self._btn(h, '🔊', self.toggle_mute)
        self.b_say = self._btn(h, '↻', self.say_now)
        self.h_clock = tk.Label(h, font=self.f_small, fg=self.MUTED, bg=self.BG)
        self.h_left = tk.Label(h, font=self.f_bold, fg=self.FG, bg=self.BG, anchor='w')
        self.h_left.pack(side='left', fill='x', expand=True)
        for wdg in (h, self.h_left, self.h_clock):
            wdg.bind('<ButtonPress-1>', self._drag_start)
            wdg.bind('<B1-Motion>', self._drag_move)
            wdg.bind('<ButtonRelease-1>', self._drag_end)
        self.hdr_widgets = [h, self.h_left, self.h_clock, self.b_col, self.b_mute, self.b_say]

        # body
        b = self.body = tk.Frame(c, bg=self.BG)
        wl = self.W - 2 * self.P - S(4)
        lab = lambda font, fg, **kw: tk.Label(b, font=font, fg=fg, bg=self.BG, anchor='w', justify='left',
                                              wraplength=wl, **kw)
        self.l_now = lab(self.f_big, self.FG, cursor='hand2')
        self.l_now.pack(fill='x', padx=self.P, pady=(S(2), 0))
        self.l_sub = lab(self.f_bold, self.FG)   # current task time + minutes left, bold
        self.l_sub.pack(fill='x', padx=self.P)
        self.cv = tk.Canvas(b, height=S(4), bg=self.BG2, highlightthickness=0, bd=0)
        self.cv.pack(fill='x', padx=self.P, pady=(S(5), S(3)))
        self.l_also = lab(self.f_small, self.MUTED)
        self.l_next = lab(self.f_norm, self.ACC, cursor='hand2')
        self.l_next.pack(fill='x', padx=self.P, pady=(S(4), S(4)))
        tk.Frame(b, bg=self.BG2, height=1).pack(fill='x', padx=self.P, pady=(S(2), S(4)))
        self.txt = tk.Text(b, height=9, width=1, font=self.f_norm, bg=self.BG, fg=self.FG, bd=0,
                           highlightthickness=0, wrap='none', cursor='hand2', padx=0, pady=0,
                           tabs=(S(44),), selectbackground=self.BG, inactiveselectbackground=self.BG)
        self.txt.pack(fill='x', padx=self.P)
        self.txt.tag_configure('next', foreground=self.ACC, font=self.f_bold)
        self.txt.tag_configure('rain', foreground=self.RAIN)
        self.txt.tag_configure('pri', foreground=self.PRI)
        self.txt.tag_configure('day', foreground=self.MUTED, font=self.f_small)
        tk.Frame(b, bg=self.BG2, height=1).pack(fill='x', padx=self.P, pady=(S(4), S(3)))
        self.l_spk = lab(self.f_small, self.MUTED)
        self.l_spk.pack(fill='x', padx=self.P, pady=(0, S(8)))
        self.l_now.bind('<Button-1>', lambda e: self.cur_main and self.detail(self.cur_main))
        self.l_next.bind('<Button-1>', lambda e: self.cur_next and self.detail(self.cur_next))

        # right-click menu
        mk = dict(tearoff=0, bg=self.BG2, fg=self.FG, activebackground=self.ACC, activeforeground='#111111')
        m = self.menu = tk.Menu(r, **mk)
        m.add_command(label="Say what's happening now", command=self.say_now)
        m.add_command(label='Repeat last spoken message', command=self.repeat)
        m.add_separator()
        m.add_command(label='Mute voice for 1 hour', command=lambda: self.mute(60))
        m.add_command(label=f"Mute voice until tomorrow {int(CONF['mute_until_hour'])}:00", command=self.mute_tomorrow)
        m.add_command(label='Unmute voice', command=lambda: self.mute(0))
        m.add_separator()
        m.add_command(label='Collapse / expand', command=self.toggle_collapse)
        op = tk.Menu(m, **mk)
        for a in (0.6, 0.75, 0.9, 1.0):
            op.add_command(label=f'{int(a * 100)} %', command=lambda a=a: self.set_alpha(a))
        m.add_cascade(label='Opacity when not hovered', menu=op)
        m.add_command(label='Move back to bottom-right', command=self.reset_pos)
        m.add_command(label='Refresh calendar now', command=self.w.force.set)
        m.add_separator()
        m.add_command(label='Quit panel and voice (back at next logon)', command=self.quit)
        r.bind_all('<Button-3>', self.popup_menu)

        self.apply_mode()
        self.update()
        self.place()
        r.deiconify()
        r.after(150, self.place)   # Windows ignores the position of a never-mapped frameless window
        r.after(1500, self.place)
        r.after(1000, self.tick)
        self.hover()
        self.fs_check()

    # -- small widgets / actions
    def _btn(self, parent, text, cmd):
        lbl = self.tk.Label(parent, text=text, font=self.f_btn, fg=self.MUTED, bg=self.BG, cursor='hand2',
                            padx=self.S(4))
        lbl.pack(side='right')
        lbl.bind('<Button-1>', lambda e: cmd())
        lbl.bind('<Enter>', lambda e: lbl.config(fg=self.FG))
        lbl.bind('<Leave>', lambda e: lbl.config(fg=self.WARN if lbl is self.b_mute and self.is_muted() else self.MUTED))
        return lbl

    def popup_menu(self, e):
        # while the menu is open the panel must not re-raise itself above it (see fs_check / place)
        self.menu_busy = True
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()
            self.root.after(300, lambda: setattr(self, 'menu_busy', False))

    def is_menu_open(self):
        return self.menu_busy or menu_open()

    def is_muted(self):
        return self.w.muted_until is not None and now_in(self.tz) < self.w.muted_until

    def mute(self, minutes):
        self.w.muted_until = (now_in(self.tz) + dt.timedelta(minutes=minutes)) if minutes else None
        self.update()

    def mute_tomorrow(self):
        t = (now_in(self.tz) + dt.timedelta(days=1)).replace(hour=int(CONF['mute_until_hour']), minute=0, second=0, microsecond=0)
        self.w.muted_until = t
        self.update()

    def toggle_mute(self):
        self.mute(0 if self.is_muted() else 60)

    def status_phrase(self):
        parts = []
        if self.cur_main:
            parts.append(f'Now: {clean(self.cur_main["title"])}, until {hhmm(self.cur_main["en"])}.')
        if self.cur_next:
            parts.append(f'Next at {hhmm(self.cur_next["s"])}: {clean(self.cur_next["title"])}.')
        return ' '.join(parts) or 'Nothing planned right now.'

    def say_now(self):
        say_async(self.status_phrase())

    def repeat(self):
        say_async(self.w.last_text or self.status_phrase())

    def set_alpha(self, a):
        self.cfg['alpha'] = a
        save_cfg(self.cfg)

    def reset_pos(self):
        self.cfg['anchor'] = None
        save_cfg(self.cfg)
        self.place()

    def quit(self):
        log('panel quit from menu')
        self.root.destroy()

    def toggle_collapse(self):
        self.cfg['collapsed'] = not self.cfg['collapsed']
        save_cfg(self.cfg)
        self.apply_mode()
        self.update()

    def apply_mode(self):
        if self.cfg['collapsed']:
            self.body.pack_forget()
            self.h_clock.pack_forget()
            self.b_col.config(text='▴')
        else:
            self.body.pack(fill='x')
            self.h_clock.pack(side='right', padx=(0, self.S(4)), before=self.h_left)
            self.b_col.config(text='▾')
        self._sig = None

    # -- drag to move (position remembered as the bottom-right corner)
    def _drag_start(self, e):
        self._dx, self._dy, self._moved = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y(), False

    def _drag_move(self, e):
        self._moved = True
        self.root.geometry(f'+{e.x_root - self._dx}+{e.y_root - self._dy}')

    def _drag_end(self, e):
        if self._moved:
            r = self.root
            self.cfg['anchor'] = [r.winfo_x() + r.winfo_width(), r.winfo_y() + r.winfo_height()]
            save_cfg(self.cfg)

    def place(self):
        self.root.update_idletasks()
        h = self.c.winfo_reqheight()
        l, t, rr, bb = work_area()
        right, bottom = self.cfg['anchor'] or (rr - self.M, bb - self.M)
        x = max(l, min(right - self.W, rr - self.W))
        y = max(t, min(bottom - h, bb - h))
        self.root.geometry(f'{self.W}x{h}+{x}+{y}')
        self._h = h

    def fit(self, text, avail):
        if self.f_bold.measure(text) <= avail:
            return text
        while text and self.f_bold.measure(text + '…') > avail:
            text = text[:-1]
        return text.rstrip() + '…'

    # -- detail window
    def detail(self, e):
        tk, S = self.tk, self.S
        if self.pop is not None:
            try:
                self.pop.destroy()
            except Exception:
                pass
        t = self.pop = tk.Toplevel(self.root)
        t.title(disp(e))
        t.configure(bg=self.BG)
        t.attributes('-topmost', True)
        tk.Label(t, text=disp(e), font=self.f_big, fg=self.FG, bg=self.BG, anchor='w', justify='left',
                 wraplength=S(440)).pack(fill='x', padx=S(14), pady=(S(12), 0))
        tk.Label(t, text=f"{e['s']:%a %d %b} · {hhmm(e['s'])}–{hhmm(e['en'])}", font=self.f_norm, fg=self.MUTED,
                 bg=self.BG, anchor='w').pack(fill='x', padx=S(14), pady=(0, S(8)))
        bar = tk.Frame(t, bg=self.BG)
        bar.pack(side='bottom', fill='x', padx=S(14), pady=S(10))
        bkw = dict(font=self.f_norm, bg=self.BG2, fg=self.FG, activebackground=self.ACC, relief='flat',
                   padx=S(10), pady=S(3), cursor='hand2')
        tk.Button(bar, text='Close', command=t.destroy, **bkw).pack(side='right')
        if e['link']:
            tk.Button(bar, text='Open in Google Calendar', command=lambda: webbrowser.open(e['link']),
                      **bkw).pack(side='right', padx=S(8))
        fr = tk.Frame(t, bg=self.BG2)
        fr.pack(fill='both', expand=True, padx=S(14))
        sb = tk.Scrollbar(fr)
        sb.pack(side='right', fill='y')
        tx = tk.Text(fr, wrap='word', font=self.f_norm, bg=self.BG2, fg=self.FG, bd=0, highlightthickness=0,
                     padx=S(10), pady=S(8), yscrollcommand=sb.set, insertbackground=self.FG)
        tx.pack(side='left', fill='both', expand=True)
        sb.config(command=tx.yview)
        tx.insert('1.0', strip_desc(e['desc']) or '(no description)')
        tx.config(state='disabled')
        t.bind('<Escape>', lambda ev: t.destroy())
        w, h = S(480), S(540)
        x = max(0, self.root.winfo_x() - w - S(10))
        y = max(0, self.root.winfo_y() + self.root.winfo_height() - h)
        t.geometry(f'{w}x{h}+{x}+{y}')
        t.focus_force()

    # -- periodic loops
    def tick(self):
        try:
            self.update()
        except Exception as ex:
            log(f'panel ERROR {ex!r}')
        self.root.after(1000, self.tick)

    def hover(self):
        try:
            r = self.root
            px, py = r.winfo_pointerxy()
            inside = r.winfo_x() <= px < r.winfo_x() + r.winfo_width() and r.winfo_y() <= py < r.winfo_y() + r.winfo_height()
            a = 1.0 if inside or self.is_menu_open() else self.cfg['alpha']
            if a != self._alpha:
                r.attributes('-alpha', a)
                self._alpha = a
        except Exception:
            pass
        self.root.after(200, self.hover)

    def fs_check(self):
        try:
            r = self.root
            fs = fullscreen_other(r.winfo_x() + r.winfo_width() // 2, r.winfo_y() + r.winfo_height() // 2) \
                if not self.hidden else fullscreen_other(*self._last_center)
            if not self.hidden:
                self._last_center = (r.winfo_x() + r.winfo_width() // 2, r.winfo_y() + r.winfo_height() // 2)
            if fs and not self.hidden:
                r.withdraw()
                self.hidden = True
            elif not fs and self.hidden:
                r.deiconify()
                self.hidden = False
                self.place()
            if not fs and not self.is_menu_open():
                r.attributes('-topmost', True)
        except Exception as ex:
            log(f'fs_check ERROR {ex!r}')
        self.root.after(2000, self.fs_check)

    def update(self):
        now = now_in(self.tz)
        w, S = self.w, self.S
        evs = list(w.events)
        cur = sorted([e for e in evs if e['s'] <= now < e['en']],
                     key=lambda e: (e['kind'] != 'p', e['en'] - e['s']))
        up = [e for e in evs if e['s'] > now]
        main = cur[0] if cur else None
        nxt = up[0] if up else None
        self.cur_main, self.cur_next = main, nxt
        muted = self.is_muted()
        self.b_mute.config(text='🔇' if muted else '🔊', fg=self.WARN if muted else self.MUTED)
        hb = self.FLASH if time.time() < w.flash_until else self.BG
        for wdg in self.hdr_widgets:
            wdg.config(bg=hb)
        left = lambda e: mins_txt(max(1, math.ceil((e['en'] - now).total_seconds() / 60))) + ' left'

        if self.cfg['collapsed']:
            s = (f'{disp(main)} · {left(main)}' if main else 'Free')
            if nxt:
                s += f'  →  {hhmm(nxt["s"])} {disp(nxt)}'
            if w.status:
                s = w.status
            avail = self.W - self.P - S(6) - sum(b.winfo_reqwidth() for b in (self.b_col, self.b_mute, self.b_say)) - S(6)
            self.h_left.config(text=self.fit(s, avail), fg=self.WARN if w.status else self.FG)
        else:
            self.h_left.config(text='Routine · ' + now.strftime('%a %d %b'), fg=self.FG)
            self.h_clock.config(text=now.strftime('%H:%M'))
            frac = 0
            if main:
                self.l_now.config(text=disp(main), fg=self.PRI if main['kind'] == 'p' else self.FG)
                self.l_sub.config(text=f'{hhmm(main["s"])}–{hhmm(main["en"])} · {left(main)}')
                frac = (now - main['s']).total_seconds() / max(1, (main['en'] - main['s']).total_seconds())
            else:
                self.l_now.config(text='Free time', fg=self.FG)
                self.l_sub.config(text='')
            cw, ch = self.cv.winfo_width(), self.cv.winfo_height()
            self.cv.delete('all')
            if frac > 0:
                self.cv.create_rectangle(0, 0, int(cw * min(1, frac)), ch, fill=self.ACC, width=0)
            others = [disp(e) for e in cur[1:]]
            if others:
                self.l_also.config(text='Also running: ' + ', '.join(others))
                if not self.l_also.winfo_ismapped():
                    self.l_also.pack(fill='x', padx=self.P, before=self.l_next)
            elif self.l_also.winfo_ismapped():
                self.l_also.pack_forget()
            if nxt:
                ins = mins_txt(max(1, math.ceil((nxt['s'] - now).total_seconds() / 60)))
                self.l_next.config(text=f'Next {hhmm(nxt["s"])} · {disp(nxt)} · in {ins}')
            else:
                self.l_next.config(text='Nothing else planned')
            sig = (w.version, tuple(e['id'] + e['s'].isoformat() for e in up))
            if sig != self._sig:
                self._sig = sig
                self.render_list(up, now)
            if w.status:
                self.l_spk.config(text='⚠ ' + w.status, fg=self.WARN)
            else:
                spk = (f'🔊 {hhmm(w.last_time)}  “{w.last_text}”' if w.last_text
                       else '🔊 The voice will read each task at its start time.')
                if muted:
                    spk = f'🔇 Voice muted until {hhmm(w.muted_until)}' + (
                        f' · last: {hhmm(w.last_time)} “{w.last_text}”' if w.last_text else '')
                self.l_spk.config(text=spk, fg=self.MUTED)
        self.root.update_idletasks()
        if self.c.winfo_reqheight() != self._h and not self.is_menu_open():
            self.place()

    def render_list(self, up, now):
        tx = self.txt
        tx.config(state='normal')
        tx.delete('1.0', 'end')
        day = now.date()
        for i, e in enumerate(up[:80]):
            if e['s'].date() != day:
                day = e['s'].date()
                tx.insert('end', f"— {e['s']:%A %d %b} —\n", ('day',))
            tags = [f'l{i}']
            if i == 0:
                tags.append('next')
            if is_rain(e['title']):
                tags.append('rain')
            if e['kind'] == 'p':
                tags.append('pri')
            tx.insert('end', f"{hhmm(e['s'])}\t{disp(e)}\n", tuple(tags))
            tx.tag_bind(f'l{i}', '<Button-1>', lambda ev, e=e: self.detail(e))
        if not up:
            tx.insert('end', 'Nothing else today.', ('day',))
        tx.delete('end-2c', 'end-1c') if up else None
        tx.config(state='disabled')
        tx.yview_moveto(0)


# ---------------------------------------------------------------- main
class DemoWorker(Worker):
    """Fake events around the current time: try the panel without a Google account (--demo)."""

    def run(self):
        now = now_in(self.tz).replace(second=0, microsecond=0)
        t = lambda m: now + dt.timedelta(minutes=m)
        p = (CONF['title_prefix'] + ' ') if CONF['title_prefix'] else ''
        rows = [(-35, 55, 'Deep work block (1 h 30)', 'r'), (-5, 10, 'Stretch + water (10 min)', 'r'),
                (20, 25, 'Team call', 'p'), (55, 20, CONF['rain_mark'] + ' ' + p + 'Walk: park loop (20 min)', 'r'),
                (80, 40, 'Lunch', 'r'), (125, 15, 'Coffee break', 'r'), (145, 120, 'Deep work block 2 (2 h)', 'r'),
                (270, 30, 'Groceries', 'r'), (310, 45, 'Cook + dinner', 'r'), (370, 30, 'Reading', 'r')]
        self.events = [dict(s=t(a), en=t(a + d), title=(x if k == 'p' or x.startswith(CONF['rain_mark']) else p + x),
                            id=f'demo{i}', kind=k, desc='Demo event. Real events show their calendar description here.',
                            link='') for i, (a, d, x, k) in enumerate(rows)]
        self.version, self.status = 1, ''
        self.last_text, self.last_time = 'Now: Stretch and water 10 minutes.', t(-5)


def main():
    ap = argparse.ArgumentParser(description='Always-on-top Google Calendar panel with spoken reminders (Windows).')
    ap.add_argument('--config', default=os.path.join(HERE, 'config.json'), help='path to config.json')
    ap.add_argument('--demo', action='store_true', help='show fake events (no Google account, no voice)')
    ap.add_argument('--test-voice', action='store_true', help='speak a test sentence and exit')
    args = ap.parse_args()
    load_config(args.config)
    if args.test_voice:
        say('Spoken reminders are working. Now: Coffee break, 10 minutes.')
        return
    try:
        lock = socket.socket()
        lock.bind(('127.0.0.1', int(CONF['lock_port']) + (1 if args.demo else 0)))
    except OSError:
        return  # already running
    set_dpi_aware()
    tz = None
    if CONF['timezone']:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(CONF['timezone'])
    worker = (DemoWorker if args.demo else Worker)(tz, speak=not args.demo)
    worker.start()
    log('started' + (' (demo)' if args.demo else ''))
    try:
        p = Panel(worker, tz)
        p.root.mainloop()
        log('panel closed, exiting')
    except Exception as ex:
        log(f'panel ERROR {ex!r}; voice only')
        while True:
            time.sleep(3600)


if __name__ == '__main__':
    main()
