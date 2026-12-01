"""A fake DynamoDB table: just enough for the mail server's Lambda (put_item, and a paged query whose filter is applied AFTER each page is read)."""


class FakeTable:
    def __init__(self, page_size=5):
        self.items, self.page_size, self.queries = [], page_size, 0

    def put_item(self, Item):
        """Like DynamoDB: an item with the same key (mailbox, id) REPLACES the old one."""
        self.items = [i for i in self.items if (i["mailbox"], i["id"]) != (Item["mailbox"], Item["id"])] + [dict(Item)]

    def query(self, **kw):
        self.queries += 1
        values = kw["ExpressionAttributeValues"]
        rows = sorted((i for i in self.items if i["mailbox"] == values[":m"]), key=lambda i: i["id"], reverse=kw.get("ScanIndexForward") is False)
        start = 0
        if "ExclusiveStartKey" in kw:
            start = next(n for n, i in enumerate(rows) if i["id"] == kw["ExclusiveStartKey"]["id"]) + 1
        page = rows[start:start + self.page_size]
        out = {"Items": [i for i in page if ":q" not in values or values[":q"] in i["subject_lc"]]}      # the filter runs AFTER the page is read
        if start + self.page_size < len(rows):
            out["LastEvaluatedKey"] = {"mailbox": values[":m"], "id": page[-1]["id"]}
        return out
