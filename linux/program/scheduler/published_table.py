
def enable_score_versions(con):
    # The caller holds the scorer's BEGIN IMMEDIATE transaction. No existing score is rewritten.
    if con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='score_table_origins'"
    ).fetchone():
        return
    con.execute(
        "CREATE TABLE score_table_origins(channel TEXT PRIMARY KEY,"
        "origin TEXT NOT NULL,baseline INTEGER NOT NULL)"
    )
    con.execute(
        "CREATE TABLE score_table_changes(seq INTEGER PRIMARY KEY AUTOINCREMENT,"
        "channel TEXT NOT NULL,"
        "path TEXT NOT NULL,token TEXT NOT NULL DEFAULT(lower(hex(randomblob(16)))))"
    )
    con.execute("CREATE INDEX score_table_changes_channel ON score_table_changes(channel,seq)")
    for channel, condition in (("pdockq2", "metric='pdockq2'"), ("optional", "metric<>'pdockq2'")):
        con.execute(
            "INSERT INTO score_table_origins VALUES(?,lower(hex(randomblob(16))),"
            "EXISTS(SELECT 1 FROM scores WHERE " + condition + "))",
            (channel,),
        )
    for name, event, refs, when in (
        ("insert", "INSERT", ("NEW",), ""),
        ("delete", "DELETE", ("OLD",), ""),
        (
            "update",
            "UPDATE",
            ("NEW",),
            "WHEN OLD.path=NEW.path AND OLD.metric=NEW.metric "
            "AND (OLD.record<>NEW.record OR OLD.stamps<>NEW.stamps)",
        ),
        ("rename", "UPDATE", ("OLD", "NEW"), "WHEN OLD.path<>NEW.path OR OLD.metric<>NEW.metric"),
    ):
        body = " ".join(
            "INSERT INTO score_table_changes(channel,path) VALUES("
            f"CASE {ref}.metric WHEN 'pdockq2' THEN 'pdockq2' ELSE 'optional' END,{ref}.path);"
            for ref in refs
        )
        con.execute(
            f"CREATE TRIGGER score_table_{name} AFTER {event} ON scores {when} BEGIN {body} END"
        )


def score_feed_page(con, channel, base, after=0, stop=None, limit=4096):
    if channel not in ("pdockq2", "optional") or type(after) is not int or after < 0:
        raise ValueError("invalid_score_cursor")
    zero = ["0" * 32, 0, ""]
    if con is None:
        return dict(
            mode="same" if base == zero else "reset", head=zero, present=False, paths=[], next=0
        )
    if not con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='score_table_origins'"
    ).fetchone():
        return None
    origin, baseline = con.execute(
        "SELECT origin,baseline FROM score_table_origins WHERE channel=?", (channel,)
    ).fetchone()
    last = con.execute(
        "SELECT seq,token FROM score_table_changes WHERE channel=? ORDER BY seq DESC LIMIT 1",
        (channel,),
    ).fetchone()
    head = [origin, *(last or (0, ""))]

    def valid(cursor):
        if (
            not isinstance(cursor, list)
            or len(cursor) != 3
            or cursor[0] != origin
            or type(cursor[1]) is not int
        ):
            return False
        if cursor[1] == 0:
            return cursor[2] == ""
        row = con.execute(
            "SELECT token FROM score_table_changes WHERE seq=? AND channel=?", (cursor[1], channel)
        ).fetchone()
        return bool(row and row[0] == cursor[2])

    if stop is not None:
        if not valid(stop):
            raise ValueError("score_cursor_replaced")
        head = stop
    present = bool(baseline or head[1])
    result = dict(mode="same", head=head, present=present, paths=[], next=0)
    if base == head:
        return result
    if not valid(base):
        if (base is None or base == zero) and not baseline:
            base = [origin, 0, ""]
        else:
            return dict(result, mode="reset")
    if base[1] > head[1] or after > head[1]:
        return dict(result, mode="reset")
    rows = con.execute(
        "SELECT seq,path FROM score_table_changes WHERE channel=? AND seq>? AND seq<=? "
        "ORDER BY seq LIMIT ?",
        (channel, max(after, base[1]), head[1], limit + 1),
    ).fetchall()
    return dict(
        result,
        mode="delta",
        from_empty=not baseline and base[1] == 0,
        paths=list(dict.fromkeys(r[1] for r in rows[:limit])),
        next=rows[limit - 1][0] if len(rows) > limit else 0,
    )
