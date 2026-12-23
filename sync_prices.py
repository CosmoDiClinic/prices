"""Обновляет цены на странице прайса из Altegio.

Запускается сам через GitHub Actions (.github/workflows/update-prices.yml).
Ключ берётся из секрета ALTEGIO_API_KEY. В этот файл ключ не вписывать!
"""
import json, os, re, sys, time, urllib.error, urllib.parse, urllib.request

LOCATION = 1264092
API = f"https://api.alteg.io/api/v3/locations/{LOCATION}"
PAGES = ["prices.html", "price.html", "index.html", "prices/index.html"]

# ---------- Правила страницы: их можно править ----------

# Эти категории Altegio на сайт не попадают
HIDDEN_CATEGORIES = {"OFFERS", "OTHERS", "GIFT CARDS"}
# Номера отдельных услуг, которые надо скрыть, через запятую
HIDDEN_SERVICES = set()

# Как категория называется на сайте. Новые категории берут название из Altegio
CATEGORY_NAMES = {
    12324875: "Consultation",
    12667501: "Botulinum Toxin Therapy",
    12913695: "Polylactic Acid",
    12899212: "Contour Plastic",
    12687554: "Skin Booster",
    12913700: "Biorevitalization",
    12665107: "Hair Treatments",
    12913707: "Lipotherapy",
    12714686: "IPL Lumecca",
    12712811: "RF-Lifting Morpheus 8",
    12665228: "All-Seasons Peels",
    12441357: "Wonder Axon",
    12313039: "Facial Cleaning",
    12313048: "Facial Treatments",
    12501020: "Microneedling USA",
    12313045: "Health Check-Up & IV Drips",
    13254040: "HydraFacial",
    14060421: "Aptos Threads",
    13471745: "Laboratory Tests",
}
BOTOX, LIPO, LAB = 12667501, 12913707, 13471745

# Название и подпись на сайте, если они отличаются от Altegio
DISPLAY = {
    13760566: ("Contour Essential", "4× Wonder Axon + 2× PB Serum Triada"),
    13760567: ("Contour Signature", "6× Wonder Axon + 3× PB Serum Medium"),
    13760568: ("Contour Élite", "8× Wonder Axon + 4× PB Serum High"),
    13845568: ("MORPHEUS8 Resurfacing", ""),
}

# Пакеты: зачёркнутая цена = сумма разовых процедур (номер услуги, количество)
WONDER, TRIADA, MEDIUM, HIGH = 12717518, 12913716, 12913717, 12913718
PACKAGES = {
    13760566: [(WONDER, 4), (TRIADA, 2)],
    13760567: [(WONDER, 6), (MEDIUM, 3)],
    13760568: [(WONDER, 8), (HIGH, 4)],
    12868938: [(12714698, 5)],  # Lumecca Face 4+1
    12868944: [(12714700, 5)],  # Lumecca Face+Decolette 4+1
    12712824: [(12712819, 4)],  # Morpheus8, 4 сессии
}

# ---------- Дальше технические вещи ----------

DATA_RE = re.compile(r"const DATA = (\{.*?\});\n", re.S)


class SyncError(Exception):
    pass


def get(path, key, params):
    url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {key}", "Accept": "application/json",
        "User-Agent": "cosmodi-price-sync"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise SyncError("Altegio не принял ключ: он истёк, отозван или скопирован не целиком.")
            if e.code in (403, 404):
                raise SyncError(f"У ключа нет доступа к {path} (код {e.code}): проверьте филиал и права на услуги.")
            if (e.code != 429 and e.code < 500) or attempt == 4:
                raise SyncError(f"Altegio ответил ошибкой {e.code} на {path}.")
            wait = e.headers.get("Retry-After") or ""
            time.sleep(min(int(wait) if wait.isdigit() else 5 * (attempt + 1), 90))
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 4:
                raise SyncError(f"Altegio недоступен: {e}")
            time.sleep(5 * (attempt + 1))


def get_all(path, key):
    rows, cursor = [], None
    while True:
        params = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        page = get(path, key, params)
        rows += page["data"]
        if not page.get("has_more"):
            return rows
        if not page.get("next_cursor") or page["next_cursor"] == cursor:
            raise SyncError("Altegio отдал список не полностью.")
        cursor = page["next_cursor"]


def price_of(service):
    """Цена в AED. Для диапазона берётся верхняя граница. Нет цены: None."""
    if service["currency"] != "AED":
        raise SyncError(f"Неожиданная валюта: {service['currency']}")
    fils = service["price_max_minor"]
    if fils is None:
        fils = service["price_min_minor"]
    return fils / 100 if fils else None


def fmt(n):
    return str(int(n)) if n == int(n) else f"{n:.2f}".rstrip("0")


def clean(name):
    return re.sub(r"\s+", " ", re.sub(r"[<>`]", "", name)).strip()


def rows_of(category):
    for g in category.get("groups", [category]):
        yield from g.get("packages", [])
        yield from g.get("items", [])


def build(services, categories, old):
    prices = {s["id"]: price_of(s) for s in services}
    old_cats = [c.get("id") for c in old["categories"]]
    old_ids = [r.get("id") for c in old["categories"] for r in rows_of(c)]
    place = {i: n for n, i in enumerate(old_ids)}
    names = {c["id"]: clean(c["name"]) for c in categories}

    by_cat = {}
    for s in services:
        cat = s["category_id"]
        if cat not in names or names[cat].upper() in HIDDEN_CATEGORIES:
            continue
        if s["id"] in HIDDEN_SERVICES or not prices[s["id"]]:
            continue
        by_cat.setdefault(cat, []).append(s)

    def row(s):
        name, sub = DISPLAY.get(s["id"], (clean(s["name"]), ""))
        r = {"id": s["id"], "name": name, "price": fmt(prices[s["id"]])}
        parts = PACKAGES.get(s["id"])
        if parts:
            r["pkg"] = True
            if all(prices.get(i) for i, _ in parts):
                full = sum(prices[i] * n for i, n in parts)
                if full > prices[s["id"]]:
                    r["old"] = fmt(full)
        if sub:
            r["sub"] = sub
        return r

    # Пакеты первыми, порядок на странице сохраняется, новое встаёт в конец, анализы всегда последние
    order = [c for c in old_cats if c in by_cat]
    order += [c for c in by_cat if c not in order]
    order.sort(key=lambda c: c == LAB)

    result = []
    for cat in order:
        items = sorted(by_cat[cat], key=lambda s: (s["id"] not in PACKAGES, place.get(s["id"], 10**6), s["id"]))
        out = {"id": cat, "category": CATEGORY_NAMES.get(cat, names[cat].title()),
               "count": len(items), "lab": cat == LAB}
        if cat == BOTOX:
            groups = {"Nabota": [], "Dysport": []}
            for s in items:
                r = row(s)
                brand = "Dysport" if "dysport" in s["name"].lower() else "Nabota"
                r["name"] = clean(re.sub(rf"\(\s*{brand}\s*\)|\b{brand}\b", "", r["name"], flags=re.I))
                groups[brand].append(r)
            out["groups"] = [{"label": k, "items": v} for k, v in groups.items() if v]
        elif cat == LIPO:
            rows = [row(s) for s in items]
            out["groups"] = [g for g in (
                {"label": "Packages", "packages": [r for r in rows if r.get("pkg")]},
                {"label": "Single treatments", "items": [r for r in rows if not r.get("pkg")]},
            ) if g.get("packages") or g.get("items")]
        else:
            out["items"] = [row(s) for s in items]
        result.append(out)
    return {"currency": "AED", "vat_note": old["vat_note"], "categories": result}


def flat(data):
    return {r["id"]: (c["category"], r["name"], r["price"])
            for c in data["categories"] for r in rows_of(c) if "id" in r}


def describe(old, new):
    a, b = flat(old), flat(new)
    lines = [f"{b[i][0]}: {b[i][1]} – {a[i][2]} → {b[i][2]}" for i in b if i in a and a[i][2] != b[i][2]]
    lines += [f"{b[i][0]}: {a[i][1]} → {b[i][1]} (название)" for i in b if i in a and a[i][1] != b[i][1]]
    lines += [f"{b[i][0]}: добавлено {b[i][1]} – {b[i][2]}" for i in b if i not in a]
    lines += [f"{a[i][0]}: убрано {a[i][1]}" for i in a if i not in b]
    return lines


def check(old, new):
    """Если пропала заметная часть услуг, похоже на сбой: страницу не трогаем."""
    for label, keep in (("процедур", False), ("анализов", True)):
        was = sum(c["count"] for c in old["categories"] if bool(c.get("lab")) == keep)
        now = sum(c["count"] for c in new["categories"] if bool(c.get("lab")) == keep)
        if now < was * 0.7:
            raise SyncError(f"Было {was} {label}, а Altegio отдал {now}. Похоже на сбой, страница не изменена.")


def main():
    key = os.environ.get("ALTEGIO_API_KEY", "").strip()
    if not key:
        raise SyncError("Не задан секрет ALTEGIO_API_KEY.")
    page = next((p for p in PAGES if os.path.exists(p)
                 and DATA_RE.search(open(p, encoding="utf-8").read())), None)
    if not page:
        raise SyncError("Не нашёл страницу прайса в репозитории.")
    html = open(page, encoding="utf-8").read()
    match = DATA_RE.search(html)
    old = json.loads(match.group(1))
    new = build(get_all("services", key), get_all("service_categories", key), old)
    check(old, new)
    changes = describe(old, new)
    if new != old:
        text = json.dumps(new, ensure_ascii=False)
        with open(page, "w", encoding="utf-8") as f:
            f.write(html[:match.start(1)] + text + html[match.end(1):])
    report = "\n".join(changes) or "Изменений нет"
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("### Прайс\n" + "\n".join(f"- {c}" for c in changes or ["Изменений нет"]) + "\n")


if __name__ == "__main__":
    try:
        main()
    except SyncError as e:
        print(f"::error::{e}")
        sys.exit(1)
