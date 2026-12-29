"""In-memory copy of one table file that keeps its line structure intact."""


class TableFile:
    def __init__(self, path, layout):
        self.path = path
        self.layout = layout
        self.lines = path.read_text(encoding="utf-8").split("\n")
        if self.lines[-1] == "":
            self.lines.pop()
        self.parse()

    def parse(self):
        """Decode every data line, naming the file and line of any failure."""
        self.rows = []
        self.index = {}
        for number, line in enumerate(self.lines):
            if not line.strip() or (number == 0 and line.rstrip("\r\n") == self.layout.header):
                continue
            try:
                record = self.layout.decode(line)
            except ValueError as exc:
                raise ValueError(f"{self.path}:{number + 1}: {exc}") from exc
            self.index.setdefault(record["id"], []).append(len(self.rows))
            self.rows.append((number, record))

    def records(self):
        return [record for _, record in self.rows]

    def positions(self, key):
        return self.index.get(key, [])

    def add(self, record):
        self.lines.append(self.layout.encode(record))
        self.index.setdefault(record["id"], []).append(len(self.rows))
        self.rows.append((len(self.lines) - 1, record))

    def set(self, position, record):
        number = self.rows[position][0]
        self.lines[number] = self.layout.encode(record)
        self.rows[position] = (number, record)

    def remove(self, positions):
        drop = {self.rows[position][0] for position in positions}
        self.lines = [line for number, line in enumerate(self.lines) if number not in drop]
        self.parse()

    def save(self, db):
        db.replace_lines(self.path, self.lines)
