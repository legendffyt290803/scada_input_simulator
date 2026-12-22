"""curses drawing and main loop of the SCADA tester."""
import curses

from editor import BUTTON, COMMAND, INSERT, NORMAL

ADDRESS_WIDTH = 13
NAME_WIDTH = 25
VALUE_WIDTH = 16
VALUE_X = ADDRESS_WIDTH + NAME_WIDTH + 1  # value offset inside a column
COLUMN_GAP = 2
HELP = {
    NORMAL: "j/k move  h/l column  { } block  gg/G  i/a/Enter edit  "
            "cc new  ^A/^X +-1  u/U undo  Tab apply  :w apply  :q quit",
    INSERT: "type value  Enter/Esc keep  ^C cancel",
    COMMAND: ":w apply  :q quit  :q! quit, drop edits  :wq  "
             ":<address> jump",
    BUTTON: "Enter apply  Tab/Esc back",
}

# Color pairs
TITLE, GROUP, PENDING, FLASH, HINT, ERROR, BUTTON_PAIR = range(1, 8)


def init_colors():
    if not curses.has_colors():
        return
    curses.start_color()
    try:
        curses.use_default_colors()
        background = -1
    except curses.error:
        background = curses.COLOR_BLACK
    orange = 208 if curses.COLORS >= 256 else curses.COLOR_YELLOW
    curses.init_pair(TITLE, curses.COLOR_BLACK, curses.COLOR_CYAN)
    curses.init_pair(GROUP, curses.COLOR_CYAN, background)
    curses.init_pair(PENDING, orange, background)
    curses.init_pair(FLASH, curses.COLOR_GREEN, background)
    curses.init_pair(HINT, curses.COLOR_WHITE, background)
    curses.init_pair(ERROR, curses.COLOR_RED, background)
    curses.init_pair(BUTTON_PAIR, curses.COLOR_BLACK, orange)


def color(pair):
    return curses.color_pair(pair) if curses.has_colors() else 0


def column_count(width, columns=0, min_width=100):
    """Columns to show: columns if set, else as many of min_width fit."""
    if columns > 0:
        return columns
    return max(1, (width + COLUMN_GAP) // (min_width + COLUMN_GAP))


class Screen:
    def __init__(self, stdscr, editor, title, columns=0, min_width=100):
        self.stdscr = stdscr
        self.editor = editor
        self.title = title
        self.columns = columns  # 0: from the terminal width
        self.min_width = min_width
        self.column_width = 80
        self.button = (0, 0)  # x range of the Apply button on line 0
        self.row_top = 1  # screen line of the first register row

    def put(self, y, x, text, attr=0, limit=None):
        """addstr clipped to the screen width (or limit); ignores the
        last cell."""
        height, width = self.stdscr.getmaxyx()
        if limit is not None:
            width = min(width, limit)
        if y >= height or x >= width:
            return x
        text = text[:max(0, width - x)]
        try:
            self.stdscr.addstr(y, x, text, attr)
        except curses.error:
            pass  # writing the bottom-right cell raises
        return x + len(text)

    def draw(self):
        editor = self.editor
        stdscr = self.stdscr
        stdscr.erase()
        height, width = stdscr.getmaxyx()
        editor.page_size = max(1, height - 3)
        editor.columns = column_count(width, self.columns, self.min_width)
        self.column_width = (width + COLUMN_GAP) // editor.columns
        editor.scroll_into_view()

        self._draw_title(width)
        layout = editor.layout()
        for shown in range(editor.columns):
            index = editor.left + shown
            if index >= len(layout):
                break
            x0 = shown * self.column_width
            limit = x0 + self.column_width - COLUMN_GAP
            for line, row in enumerate(layout[index]):
                if row is None:
                    continue
                kind, item = editor.rows[row]
                y = self.row_top + line
                if kind == "group":
                    self.put(y, x0, item.title,
                             color(GROUP) | curses.A_BOLD, limit)
                else:
                    self._draw_field(y, x0, limit, item)
        self.put(height - 2, 0, HELP[editor.mode], curses.A_DIM)
        self._draw_status(height - 1)
        stdscr.refresh()

    def _draw_title(self, width):
        editor = self.editor
        self.put(0, 0, " " * width, color(TITLE))
        self.put(0, 0, f" {self.title}", color(TITLE) | curses.A_BOLD)
        pending = len(editor.pending)
        label = f"[ Apply ({pending}) ]"
        x = max(0, width - len(label) - 1)
        attr = color(BUTTON_PAIR) | curses.A_BOLD
        if editor.mode == BUTTON:
            attr |= curses.A_REVERSE
        elif not pending:
            attr = color(TITLE)
        self.put(0, x, label, attr)
        self.button = (x, x + len(label))

    def _draw_field(self, y, x0, limit, field):
        editor = self.editor
        current = field is editor.field
        name_attr = curses.A_REVERSE if current else 0

        def put(x, text, attr=0):
            return self.put(y, x, text, attr, limit)

        x = put(x0, f" {field.label:<{ADDRESS_WIDTH - 1}}", name_attr)
        x = put(x, f"{field.name:<{NAME_WIDTH}}", name_attr)
        x = put(x, " ")
        value_x = x
        if current and editor.mode == INSERT:
            x = put(x, editor.buffer,
                    color(PENDING) | curses.A_BOLD | curses.A_UNDERLINE)
        elif editor.is_pending(field):
            new = field.format(editor.shown_value(field))
            live = field.format(editor.live_value(field))
            x = put(x, new, color(PENDING) | curses.A_BOLD)
            x = put(x, f" ({live})")
        else:
            attr = color(FLASH) | curses.A_BOLD if editor.flashing(field) \
                else 0
            x = put(x, field.format(editor.live_value(field)), attr)
        x = max(x + 1, value_x + VALUE_WIDTH)
        put(x, field.describe(editor.effective()), curses.A_DIM)

    def _draw_status(self, y):
        editor = self.editor
        if editor.mode == COMMAND:
            self.put(y, 0, ":" + editor.command)
        elif editor.message:
            attr = color(ERROR) | curses.A_BOLD if editor.message_error \
                else 0
            self.put(y, 0, editor.message, attr)
        elif editor.mode != NORMAL:
            self.put(y, 0, f"-- {editor.mode} --", curses.A_BOLD)

    def place_cursor(self):
        editor = self.editor
        height, _ = self.stdscr.getmaxyx()
        try:
            if editor.mode == INSERT:
                column, line = editor.position(editor.cursor)
                x0 = (column - editor.left) * self.column_width
                x = x0 + VALUE_X + editor.buffer_pos
                self.stdscr.move(self.row_top + line, x)
                curses.curs_set(1)
            elif editor.mode == COMMAND:
                self.stdscr.move(height - 1, 1 + len(editor.command))
                curses.curs_set(1)
            else:
                curses.curs_set(0)
        except curses.error:
            pass

    def click(self, x, y):
        editor = self.editor
        if y == 0 and self.button[0] <= x < self.button[1]:
            editor.mode = NORMAL
            editor.apply()
            return
        if editor.mode != NORMAL or y < self.row_top:
            return
        layout = editor.layout()
        column = editor.left + x // self.column_width
        line = y - self.row_top
        if column >= len(layout) or line >= len(layout[column]):
            return
        row = layout[column][line]
        if row is not None and editor.rows[row][0] == "field":
            editor.move_to(editor.field_rows.index(row))


def run(stdscr, editor, title, refresh_interval, columns=0,
        min_width=100):
    curses.raw()  # Ctrl-C reaches the editor, as in vim
    stdscr.keypad(True)
    stdscr.timeout(int(refresh_interval * 1000))
    curses.mousemask(curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED)
    init_colors()
    screen = Screen(stdscr, editor, title, columns, min_width)
    while not editor.quit:
        editor.refresh()
        screen.draw()
        screen.place_cursor()
        key = stdscr.getch()
        if key == -1 or key == curses.KEY_RESIZE:
            continue
        if key == curses.KEY_MOUSE:
            try:
                _, x, y, _, _ = curses.getmouse()
            except curses.error:
                continue
            screen.click(x, y)
            continue
        editor.handle_key(key)
