# Routine panel

A small always-on-top panel for Windows that shows your Google Calendar day and **reads each event out loud when it starts**.

![Routine panel, expanded and collapsed (demo data)](docs/screenshot.png)

## Features

- **Spoken reminders** using the built-in Windows voices (SAPI). For example: *"Now: Lunch, until 12:40. Then: Walk: park loop, 20 minutes, rain expected, take an umbrella."* Events that start within 3 minutes of each other are read as one sentence.
- **Panel**, frameless and always on top in the bottom-right corner. It is semi-transparent and becomes opaque when you hover it. It shows:
  - the current event in large text, with its time and the minutes left in bold, plus a progress bar
  - events running at the same time, the next event with a countdown, and the rest of the day in a scrollable list
  - the last spoken message
- **Collapsible** to a single line: `Lunch · 12 min left → 12:45 Walk…`
- **Click an event** to read its full description, with a link to open it in Google Calendar.
- **Right-click menu**: say what's happening now, repeat the last message, mute for 1 hour or until tomorrow morning, opacity, move back to the corner, refresh, quit.
- **Drag the header** to move the panel. Its position and collapsed state are remembered.
- **Hides itself** while another app is full screen (videos, games). The voice keeps working.
- Shows timed events from your **main calendar** too, in orange with 📅. These are shown but not spoken.
- **Read-only** access to Google Calendar. Everything runs locally.

## Requirements

- Windows 10 or 11
- Python 3.10+ with Tk. The python.org installer includes Tk by default.
- A Google account

## Setup

1. **Install the dependencies**
   ```
   pip install -r requirements.txt
   ```
2. **Try it without a Google account** (fake events, no voice):
   ```
   python routine_panel.py --demo
   ```
3. **Create a Google OAuth client.** This is a one-time step and the client stays in your own Google Cloud project:
   1. Go to <https://console.cloud.google.com/>, create a project, and enable the **Google Calendar API**.
   2. Open **OAuth consent screen**, choose *External*, and add your own address as a *test user*.
   3. Open **Credentials** → *Create credentials* → *OAuth client ID* → *Desktop app*. Download the JSON file and save it as `client_secret.json` next to `routine_panel.py`.
4. **Configure.** Copy `config.example.json` to `config.json` and set `calendar_name` to the calendar whose events should be spoken. Create a dedicated calendar for your routine if you like.
5. **Run it**
   ```
   python routine_panel.py
   ```
   The first run opens your browser to sign in and grant read-only Calendar access. The token is saved as `token.json` next to the config file.
6. **Test the voice** (optional):
   ```
   python routine_panel.py --test-voice
   ```

## Start at logon (Task Scheduler)

Open Task Scheduler and choose **Create Task** (not *Basic Task*):

- **General:** choose *Run only when user is logged on*. Otherwise you get no window and no sound.
- **Triggers:** *At log on*, for your user.
- **Actions:** *Start a program*
  - Program: the full path to `pythonw.exe` (for example `C:\Python312\pythonw.exe`). `pythonw` runs without a console window.
  - Arguments: `"C:\path\to\routine_panel.py"`, plus `--config "C:\path\to\config.json"` if the config file is somewhere else.
- **Conditions:** untick *Start the task only if the computer is on AC power*.
- **Settings:** untick *Stop the task if it runs longer than…*. The panel runs all day.

Only one copy can run at a time, because the panel holds a localhost lock port. If you start it again, the new copy exits.

## Calendar conventions (optional)

- **Title prefix:** if your routine events start with a tag like `[R] `, set `title_prefix` and the tag is hidden on screen and in speech.
- **Rain mark:** titles starting with `☔` (the `rain_mark` setting) are shown in blue and spoken with *"rain expected, take an umbrella"*. A separate weather script can add or remove the mark.
- **Durations in titles** like `(20 min)` are spoken as "20 minutes", and `(2 h 25)` is dropped.
- **End time:** events of 20 minutes or more get *"until HH:MM"*, except titles containing `Sleep`.

## Configuration (`config.json`)

| Key | Default | Meaning |
|---|---|---|
| `calendar_name` | `"Routine"` | Calendar whose events are shown and spoken |
| `show_primary` | `true` | Also show (not speak) timed events of your main calendar |
| `timezone` | `""` | IANA time zone such as `"America/New_York"`. Empty means Windows local time |
| `title_prefix` | `"[R]"` | Tag hidden from titles |
| `rain_mark` | `"☔"` | Rain marker at the start of titles |
| `voice` | `"Microsoft Zira Desktop"` | Any installed SAPI voice (Settings → Time & language → Speech) |
| `rate` | `0` | Speech rate, from -10 to 10 |
| `group_minutes` | `3` | Events starting within this window are read as one sentence |
| `refresh_seconds` | `600` | How often the calendar is fetched |
| `mute_until_hour` | `7` | Hour at which *Mute until tomorrow* ends |
| `lock_port` | `47613` | Localhost port used as the single-instance lock |
| `token_file` | `"token.json"` | OAuth token. Relative paths resolve next to the config file |
| `client_secret_file` | `"client_secret.json"` | OAuth client from step 3 |
| `save_refreshed_token` | `true` | Write the refreshed access token back to `token_file` |

The panel's own state (position, collapsed, opacity) is saved in `routine_panel_state.json` and the log in `routine_panel.log`, both next to the config file.

## Privacy

- The app requests only the `calendar.readonly` scope.
- Your token, config, state and log stay on your PC and are listed in `.gitignore`.
- The only network calls go to the Google Calendar API.
- The log contains the spoken sentences, which include event titles.

## Limitations

- Windows only: it uses SAPI speech and Win32 calls for the work area and full-screen detection.
- The panel sits on the primary monitor.
- It only speaks while the PC is awake and unmuted.

## License

No licence: all rights reserved.
