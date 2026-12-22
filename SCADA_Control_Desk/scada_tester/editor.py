"""Editor state of the SCADA tester: cursor, vim modes and pending edits.

Kept apart from the curses drawing so it can be tested without a terminal.
Edited values stay pending until applied; apply() writes them to the
store in address order, with the Command ID (40001) last, as SCADA must
(note.md 6).
"""
import curses
import time

from register_map import COMMAND_ID_ADDR

NORMAL = "NORMAL"
INSERT = "INSERT"
COMMAND = "COMMAND"
BUTTON = "APPLY"

ESC = 27
TAB = 9
ENTER_KEYS = (10, 13, curses.KEY_ENTER)
BACKSPACE_KEYS = (curses.KEY_BACKSPACE, 127, 8)
FLASH_SECONDS = 1.5  # a value changed by a client is highlighted this long


def ctrl(char):
    return ord(char) & 0x1F


class Editor:
    def __init__(self, groups, store, clock=time.monotonic):
        self.groups = groups
        self.store = store
        self.clock = clock
        self.rows = []  # ("group", Group) or ("field", Field)
        self.fields = []  # selectable fields, in display order
        self.field_rows = []  # row index of each field
        for group in groups:
            self.rows.append(("group", group))
            for field in group.fields:
                self.field_rows.append(len(self.rows))
                self.rows.append(("field", field))
                self.fields.append(field)
        addresses = [a for f in self.fields for a in f.addresses]
        self.first_address = min(addresses)
        self.last_address = max(addresses)

        self.cursor = 0
        self.page_size = 20  # lines per column, set by the UI
        self.columns = 1  # columns shown side by side, set by the UI
        self.left = 0  # first visible layout column
        self._layout = None  # (page_size, columns of rows), see layout()
        self.mode = NORMAL
        self.pending = {}  # address -> raw value not applied yet
        self.live = {}  # address -> raw value in the store
        self.changed_at = {}  # address -> time a client changed it
        self.buffer = ""  # INSERT: value being typed
        self.buffer_pos = 0
        self.command = ""  # COMMAND: text after ":"
        self.message = ""
        self.message_error = False
        self.count = ""  # NORMAL: count typed before a motion
        self.prefix = ""  # NORMAL: first key of "gg" / "cc"
        self.quit = False
        self.refresh()

    # --- Values ---

    def refresh(self):
        """Read the store again; remember which values a client changed."""
        count = self.last_address - self.first_address + 1
        values = self.store.read(self.first_address, count)
        now = self.clock()
        live = {self.first_address + i: v for i, v in enumerate(values)}
        if self.live:
            for address, value in live.items():
                if self.live.get(address) != value:
                    self.changed_at[address] = now
        self.live = live

    def effective(self):
        """Live values with the pending ones on top."""
        regs = dict(self.live)
        regs.update(self.pending)
        return regs

    @property
    def field(self):
        return self.fields[self.cursor]

    def is_pending(self, field):
        return any(a in self.pending for a in field.addresses)

    def live_value(self, field):
        return field.value(self.live)

    def shown_value(self, field):
        return field.value(self.effective())

    def flashing(self, field):
        now = self.clock()
        return any(now - self.changed_at.get(a, -FLASH_SECONDS) < FLASH_SECONDS
                   for a in field.addresses)

    def set_pending(self, field, raws):
        for address, raw in zip(field.addresses, raws):
            if raw == self.live.get(address):
                self.pending.pop(address, None)
            else:
                self.pending[address] = raw

    def apply(self):
        """Write every pending value, the Command ID last."""
        if not self.pending:
            self.say("Nothing to apply")
            return
        order = sorted(self.pending,
                       key=lambda a: (a == COMMAND_ID_ADDR, a))
        for address in order:
            self.store.write(address, [self.pending[address]])
        count = len(order)
        last = " (40001 last)" if COMMAND_ID_ADDR in self.pending else ""
        self.pending.clear()
        self.refresh()
        self.say(f"Applied {count} register{'s' * (count != 1)}{last}")

    def say(self, message, error=False):
        self.message = message
        self.message_error = error

    # --- Movement ---

    def move_to(self, index):
        self.cursor = max(0, min(len(self.fields) - 1, index))

    def group_starts(self):
        starts, index = [], 0
        for group in self.groups:
            starts.append(index)
            index += len(group.fields)
        return starts

    def next_group(self, count):
        for _ in range(count):
            later = [s for s in self.group_starts() if s > self.cursor]
            self.move_to(later[0] if later else len(self.fields) - 1)

    def prev_group(self, count):
        for _ in range(count):
            earlier = [s for s in self.group_starts() if s < self.cursor]
            self.move_to(earlier[-1] if earlier else 0)

    def go_to_address(self, address):
        for index, field in enumerate(self.fields):
            if address in field.addresses:
                self.move_to(index)
                return True
        return False

    # --- Layout: rows flowed into columns of page_size lines ---

    def layout(self):
        """Columns of row indices (None = blank line between groups).

        A group stays whole in one column when it fits, otherwise it
        continues in the next column.
        """
        size = max(1, self.page_size)
        if self._layout is not None and self._layout[0] == size:
            return self._layout[1]
        spans, start = [], 0
        for group in self.groups:
            spans.append((start, start + 1 + len(group.fields)))
            start = spans[-1][1]
        columns, column = [], []
        for start, end in spans:
            if column and len(column) + 1 + (end - start) > size:
                columns.append(column)
                column = []
            if column:
                column.append(None)
            for row in range(start, end):
                if len(column) == size:
                    columns.append(column)
                    column = []
                column.append(row)
        if column:
            columns.append(column)
        self._layout = (size, columns)
        return columns

    def position(self, field_index):
        """(layout column, line) of a field."""
        row = self.field_rows[field_index]
        for index, column in enumerate(self.layout()):
            if row in column:
                return index, column.index(row)
        raise ValueError(field_index)

    def move_columns(self, count):
        """Move to the field at the same line count columns away."""
        columns = self.layout()
        column, line = self.position(self.cursor)
        target = max(0, min(len(columns) - 1, column + count))
        if target == column:
            return
        rows = columns[target]
        fields = [(i, r) for i, r in enumerate(rows)
                  if r is not None and self.rows[r][0] == "field"]
        below = [r for i, r in fields if i >= line]
        row = below[0] if below else fields[-1][1]
        self.move_to(self.field_rows.index(row))

    def scroll_into_view(self):
        """Adjust left so the cursor's column is visible."""
        column, _ = self.position(self.cursor)
        shown = max(1, self.columns)
        if column < self.left:
            self.left = column
        elif column >= self.left + shown:
            self.left = column - shown + 1
        last = max(0, len(self.layout()) - shown)
        self.left = max(0, min(self.left, last))

    # --- Keys ---

    def handle_key(self, key):
        handler = {
            NORMAL: self._normal_key,
            INSERT: self._insert_key,
            COMMAND: self._command_key,
            BUTTON: self._button_key,
        }[self.mode]
        handler(key)
        self.scroll_into_view()

    def _take_count(self, default=1):
        count = int(self.count) if self.count else default
        self.count = ""
        return count

    def _start_insert(self, text, at_end=True):
        self.mode = INSERT
        self.buffer = text
        self.buffer_pos = len(text) if at_end else 0
        self.say("")

    def _normal_key(self, key):
        char = chr(key) if 0 <= key < 256 else ""
        if self.prefix:
            prefix, self.prefix = self.prefix, ""
            if prefix == "g" and char == "g":
                self.move_to(self._take_count(1) - 1)
                return
            if prefix == "c" and char in ("c", "w"):
                self.count = ""
                self._start_insert("")
                return
            self.count = ""
            return
        if char.isdigit() and (char != "0" or self.count):
            self.count += char
            return
        page = max(1, self.page_size)
        if char == "j" or key in (curses.KEY_DOWN, ctrl("n")):
            self.move_to(self.cursor + self._take_count())
        elif char == "k" or key in (curses.KEY_UP, ctrl("p")):
            self.move_to(self.cursor - self._take_count())
        elif char == "G":
            last = len(self.fields)
            self.move_to(self._take_count(last) - 1)
        elif char in ("g", "c"):
            self.prefix = char
        elif key == ctrl("d"):
            self.move_to(self.cursor + self._take_count(page // 2))
        elif key == ctrl("u"):
            self.move_to(self.cursor - self._take_count(page // 2))
        elif char == "l" or key == curses.KEY_RIGHT:
            self.move_columns(self._take_count())
        elif char == "h" or key == curses.KEY_LEFT:
            self.move_columns(-self._take_count())
        elif key in (ctrl("f"), curses.KEY_NPAGE):
            self.move_columns(max(1, self.columns) * self._take_count())
        elif key in (ctrl("b"), curses.KEY_PPAGE):
            self.move_columns(-max(1, self.columns) * self._take_count())
        elif char == "}":
            self.next_group(self._take_count())
        elif char == "{":
            self.prev_group(self._take_count())
        elif char in ("i", "I"):
            self.count = ""
            text = self.field.format(self.shown_value(self.field))
            self._start_insert(text, at_end=False)
        elif char in ("a", "A") or key in ENTER_KEYS:
            self.count = ""
            self._start_insert(self.field.format(
                self.shown_value(self.field)))
        elif char in ("s", "S", "C"):
            self.count = ""
            self._start_insert("")
        elif key in (ctrl("a"), ctrl("x")):
            step = self._take_count()
            self._increment(step if key == ctrl("a") else -step)
        elif char == "u":
            self.count = ""
            for address in self.field.addresses:
                self.pending.pop(address, None)
            self.say("Undone")
        elif char == "U":
            self.count = ""
            count = len(self.pending)
            self.pending.clear()
            self.say(f"Undid {count} pending register"
                     f"{'s' * (count != 1)}")
        elif key == TAB:
            self.count = ""
            self.mode = BUTTON
            self.say("")
        elif char == ":":
            self.count = ""
            self.mode = COMMAND
            self.command = ""
            self.say("")
        elif key == ESC:
            self.count = ""
            self.say("")
        elif key == ctrl("c"):
            self.count = ""
            self.say("Type  :q  and press <Enter> to quit")

    def _increment(self, step):
        field = self.field
        value = self.shown_value(field) + step
        try:
            raws = field.parse(field.format(value))
        except ValueError as e:
            self.say(f"{field.address}: {e}", error=True)
            return
        self.set_pending(field, raws)

    def _insert_key(self, key):
        if key in (ESC,) + ENTER_KEYS:
            try:
                raws = self.field.parse(self.buffer)
            except ValueError as e:
                self.say(f"{self.field.address}: {e}", error=True)
                return
            self.set_pending(self.field, raws)
            self.mode = NORMAL
            self.say("")
        elif key == ctrl("c"):
            self.mode = NORMAL
            self.say("Edit cancelled")
        elif key in BACKSPACE_KEYS:
            if self.buffer_pos > 0:
                pos = self.buffer_pos
                self.buffer = self.buffer[:pos - 1] + self.buffer[pos:]
                self.buffer_pos -= 1
        elif key == curses.KEY_DC:
            pos = self.buffer_pos
            self.buffer = self.buffer[:pos] + self.buffer[pos + 1:]
        elif key == curses.KEY_LEFT:
            self.buffer_pos = max(0, self.buffer_pos - 1)
        elif key == curses.KEY_RIGHT:
            self.buffer_pos = min(len(self.buffer), self.buffer_pos + 1)
        elif key in (curses.KEY_HOME, ctrl("a")):
            self.buffer_pos = 0
        elif key in (curses.KEY_END, ctrl("e")):
            self.buffer_pos = len(self.buffer)
        elif key == ctrl("u"):
            self.buffer = self.buffer[self.buffer_pos:]
            self.buffer_pos = 0
        elif 32 <= key < 127:
            pos = self.buffer_pos
            self.buffer = self.buffer[:pos] + chr(key) + self.buffer[pos:]
            self.buffer_pos += 1

    def _command_key(self, key):
        if key == ESC or key == ctrl("c"):
            self.mode = NORMAL
        elif key in ENTER_KEYS:
            self.mode = NORMAL
            self.run_command(self.command.strip())
        elif key in BACKSPACE_KEYS:
            if not self.command:
                self.mode = NORMAL
            self.command = self.command[:-1]
        elif 32 <= key < 127:
            self.command += chr(key)

    def run_command(self, command):
        if command == "w":
            self.apply()
        elif command in ("wq", "x"):
            self.apply()
            self.quit = True
        elif command == "q":
            if self.pending:
                self.say(f"E37: {len(self.pending)} pending register(s) "
                         "not applied (add ! to override, :w to apply)",
                         error=True)
            else:
                self.quit = True
        elif command == "q!":
            self.quit = True
        elif command.isdigit():
            if not self.go_to_address(int(command)):
                self.say(f"No register {command}", error=True)
        elif command:
            self.say(f"E492: Not an editor command: {command}", error=True)

    def _button_key(self, key):
        if key in ENTER_KEYS or key == ord(" "):
            self.mode = NORMAL
            self.apply()
        elif key == ord(":"):
            self.mode = COMMAND
            self.command = ""
        else:
            self.mode = NORMAL
