# Software > Versions: Export to Excel by source

Use [the launch steps](../SKILL.md) with `seeded_app.py start` **before**
the backend first starts. Use a separate scratch database and free backend
and Vite ports. The [seeded pages](seeded-pages.md) setup gives the inventory
router `load-rtr-000001` a tracked version. A fresh unseeded database can
have no Source options besides All sources.

After the doctor confirms the scratch app, run from the checkout root,
substituting its Vite port for `<ui>`:

```sh
.venv/Scripts/python.exe .claude/skills/verify-plexus/features/software-export-download.py --ui <ui>
```

The [journey](software-export-download.py) signs in as the dev admin in a
fresh headless browser, enables the new interface and opens `/software`.
It waits for **Versions** to be selected and the router to appear, then
changes **Source** from **All sources** to **Inventory**.

The printed evidence folder should contain:

- `01-all` and `02-inventory` screenshots and page text. The accompanying
  `-link.txt` files record the selected value and the **Export to Excel**
  address read from the page. The first has no `source` parameter; the
  second should show `/api/software/export?source=inventory`.
- The `.xlsx` saved by clicking that link. The journey reads the workbook:
  **Summary** must show **Source** as **Inventory**, and **Devices** must
  include the seeded router and no other source. It prints the file path,
  size and row count.

Keep the evidence outside the checkout. Stop the two servers and use
`seeded_app.py stop <id>` for this scratch database when finished.
