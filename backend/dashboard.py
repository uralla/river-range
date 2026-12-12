#!/usr/bin/env python3
"""Combined River Range live monitor and local action menu."""
import argparse
import curses
import os
from pathlib import Path
import re
import threading
import time

import manager
import monitor
import operations

ANSI = re.compile(r"(\033\[[0-9;]*m)")


class Live:
    def __init__(self, work, unit):
        self.mode = "main"
        self.rows = ["Читаю статус процессов…"]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.poll, args=(work, unit), daemon=True)

    def poll(self, work, unit):
        seen = set()
        while not self.stop.is_set():
            try:
                self.rows = monitor.view(work, unit, seen, self.mode)
            except (OSError, ValueError, KeyError, TypeError) as err:
                self.rows = ["Статус временно недоступен: " + monitor.CONTROL.sub(" ", str(err))]
            self.stop.wait(2)


def pack(entries, width, selected=None):
    """Fit multiple numbered items on each line without truncating normal terminals."""
    rows, line, hits, used = [], "", [], 0
    for key, (title, _) in entries.items():
        label = f"{key}. {title}"
        cell = f"\033[7m{label}\033[0m" if key == selected else label
        if line and used + 5 + len(label) >= width:
            rows.append(line)
            line, used = "", 0
        if line:
            line += "  ·  "
            used += 5
        hits.append((len(rows), used, used+len(label), key))
        line += cell
        used += len(label)
    if line:
        rows.append(line)
    return rows, hits


def palette():
    if not curses.has_colors() or "NO_COLOR" in os.environ:
        return {}
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    result = {}
    for i, (code, color) in enumerate(zip(("1;36","1;32","1;33","1;31"),
                (curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED)), 1):
        try:
            curses.init_pair(i, color, bg)
            result[f"\033[{code}m"] = curses.color_pair(i) | curses.A_BOLD
        except curses.error:
            break
    result["\033[2m"] = curses.A_DIM
    return result


def line(screen, y, color_text, width, colors, attr=0):
    x = 0
    for part in ANSI.split(color_text):
        if part.startswith("\033["):
            attr = curses.A_REVERSE if part == "\033[7m" else colors.get(part, 0)
            continue
        if not part or x >= width-1:
            continue
        part = part[:width-1-x]
        try:
            screen.addstr(y,x,part,attr)
        except curses.error:
            pass
        x += len(part)


def perform(screen, config, work, command):
    curses.def_prog_mode()
    curses.endwin()
    try:
        print("\nRiver Range\n", flush=True)
        operations.execute(config, work, command)
        input("\nEnter — вернуться к монитору… ")
    except (OSError, EOFError, KeyboardInterrupt) as err:
        if isinstance(err, OSError):
            print(f"Не выполнено: {err}", flush=True)
            time.sleep(1)
    finally:
        curses.reset_prog_mode()
        screen.clearok(True)


def dashboard(screen, config, work, unit):
    curses.noecho()
    curses.cbreak()
    screen.keypad(True)
    screen.timeout(125)
    curses.set_escdelay(40)
    try:
        curses.mousemask(curses.BUTTON1_CLICKED)
    except curses.error:
        pass
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    colors = palette()
    live = Live(work, unit)
    live.thread.start()
    page, typed, note, scroll = "main", "", "", 0
    selected = None
    try:
        while True:
            size, width = screen.getmaxyx()
            screen.erase()
            clicks = []
            heading, entries = operations.PAGES[page]
            keys = list(entries)
            if selected not in keys:
                selected = keys[0] if keys else None
            if size < 18 or width < 60:
                notice = "Увеличьте окно терминала (60×18). Q — выход."
                line(screen, 0, notice, width, colors)
            else:
                focus = typed if typed in entries else selected
                list_rows, hits = pack(entries, width, focus)
                nav = "Q или 0 — выход" if page == "main" else "0 — назад, Q — выход"
                hint = note or " "
                bar = [f"{heading}  ·  ↑↓ выбор  ·  PgUp/PgDn журнал", *list_rows, hint,
                       f"Enter — открыть  ·  {nav}  ·  Номер: {typed}"]
                cap = max(3, size - 5)
                if len(bar) > cap:
                    bar = bar[:cap-2] + bar[-2:]
                split = max(1, size-len(bar))
                clicks = [(split+1+i, x, end, choice) for i,x,end,choice in hits
                          if i < len(bar)-3]
                rows = live.rows
                line(screen, 0, "RIVER RANGE  ·  ЖИВОЙ МОНИТОР", width, colors, curses.A_BOLD)
                slots = split-1
                top = 1 if rows and rows[0].startswith("River Range") else 0
                remaining = rows[top:]
                scroll = min(scroll, max(0,len(remaining)-slots))
                shown = remaining[scroll:scroll+slots]
                tick = int(time.monotonic() * 8)
                for i, row in enumerate(shown, 1):
                    line(screen, i, monitor.frame_row(row, bool(colors), tick), width, colors)
                for i, row in enumerate(bar, split):
                    line(screen, i, row, width, colors, curses.A_BOLD if i == split else 0)
            screen.refresh()
            key = screen.getch()
            if key in (ord("q"),ord("Q")):
                return
            if key == curses.KEY_MOUSE:
                try:
                    _, x, y, _, event = curses.getmouse()
                    if event & curses.BUTTON1_CLICKED:
                        for row, start, end, choice in clicks:
                            if y == row and start <= x < end:
                                selected, typed = choice, ""
                                break
                except curses.error:
                    pass
            elif keys and key in (curses.KEY_UP,curses.KEY_DOWN,curses.KEY_LEFT,curses.KEY_RIGHT,9):
                step = -1 if key in (curses.KEY_UP,curses.KEY_LEFT) else 1
                selected = keys[(keys.index(selected) + step) % len(keys)]
                typed = ""
            elif key == curses.KEY_NPAGE:
                scroll = min(max(0,len(live.rows)-1), scroll+4)
            elif key == curses.KEY_PPAGE:
                scroll = max(0,scroll-4)
            elif key == 27:
                typed = ""
            elif key in (curses.KEY_BACKSPACE, 127, 8):
                typed = typed[:-1]
            elif ord("0") <= key <= ord("9") and len(typed) < 2:
                typed += chr(key)
            elif key in (10,13,curses.KEY_ENTER):
                choice, typed = typed or selected, ""
                if choice == "0":
                    if page == "main":
                        return
                    selected = next((k for k,(_,v) in operations.PAGES["main"][1].items() if v==page),None)
                    page, live.mode, note, scroll = "main","main","",0
                    continue
                if choice not in entries:
                    note = "Выбери номер из меню."
                    continue
                action = entries[choice][1]
                selected, note = choice, ""
                if isinstance(action,str):
                    page, selected, scroll = action, None, 0
                    live.mode = page if page in ("tiles","processes") else "main"
                else:
                    perform(screen, config, work, action)
    except KeyboardInterrupt:
        pass
    finally:
        live.stop.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=manager.DEFAULT_ROOT/"backend-config.json")
    parser.add_argument("--unit", choices=monitor.UNITS+monitor.SYSTEM_UNITS, default=monitor.UNITS[0])
    args = parser.parse_args()
    if not (os.isatty(0) and os.isatty(1)) or os.getenv("TERM") in (None, "", "dumb"):
        parser.exit(2, "Откройте ./.start в интерактивном терминале exje-bkp.\n")
    config = args.config.resolve()
    try:
        work = manager.Manager(config).root/"work"
    except (OSError, ValueError, RuntimeError) as err:
        if config.is_file():
            parser.exit(1, f"Не удалось прочитать конфигурацию: {err}\n")
        work = config.parent/"work"
    curses.wrapper(dashboard, config, work, args.unit)


if __name__ == "__main__":
    main()
