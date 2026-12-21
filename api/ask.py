"""Ask your data API (Text-to-SQL). Vercel runs this file as /api/ask; ask_server.py uses it locally."""
import json, os, re, sqlite3, time, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
_envf = os.path.join(HERE, "..", ".env")
env = dict(l.split("=", 1) for l in open(_envf).read().splitlines() if "=" in l and not l.startswith("#")) if os.path.exists(_envf) else {}
env.update({k: v for k, v in os.environ.items() if k.startswith("GEMINI_")})
KEY = env["GEMINI_API_KEY"].strip()
MODEL = env.get("GEMINI_TEXT_MODEL", "gemini-2.5-flash").strip()
MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", MODEL]  # lite first: answers in a few seconds

TABLES = {
    "requirements": ("One row per thing someone wants to BUY or has to SELL. side = 'BUY' (buyer wants it) or 'SELL' (seller has stock). "
                     "Comes from saved contacts (contact_id set) and from live marketplace listings on gsmExchange / Kadorf (listing_id set; contact_id set only if a rep already took it). "
                     "person = contact person, company = business name. city / country of the person. brand, model (e.g. 'iPhone 16 128GB', 'GeForce RTX 5090'), "
                     "category (Phone, Watch, Audio, SSD, Hard drive, Graphics card...). qty = pieces. price = price per piece in currency (INR, USD or EUR), NULL if not given; "
                     "price_inr = same price converted to rupees (USD*85, EUR*92) - use it to compare or filter prices. condition e.g. 'New', 'Used, A grade', 'Refurbished'. "
                     "source = where it came from: 'gsmExchange', 'Kadorf', or how the rep met them ('WhatsApp group', 'Exhibition', 'Referral', 'IndiaMART', 'Market visit', 'Cold call', 'Instagram', 'Walk-in'). "
                     "owner = sales rep who owns the contact (NULL = nobody has taken this marketplace listing yet). posted_at = 'YYYY-MM-DD HH:MM'."),
    "contacts": ("Saved buyers and sellers (the CRM). status: active / archived / optedout. overseas 1 = outside India. owner = sales rep name. added_at date. "
                 "Join requirements.contact_id = contacts.id."),
    "deals": "Deals the reps are working on. contact_id -> contacts.id. product, qty, price per piece in INR, stage (Quoted, Negotiation, Won, Lost...), created_at, won_at.",
    "team": "The sales team: name, role (admin / rep), phone.",
}

def build_db(data):
    con = sqlite3.connect(":memory:")
    cols = {
        "requirements": ["id", "side", "contact_id", "listing_id", "person", "company", "city", "country", "brand", "model", "category", "qty",
                         "price", "currency", "price_inr", "condition", "source", "owner", "posted_at"],
        "contacts": ["id", "name", "company", "phone", "city", "country", "overseas", "source", "owner", "status", "added_at"],
        "deals": ["contact_id", "product", "qty", "price", "stage", "created_at", "won_at"],
        "team": ["name", "role", "phone"],
    }
    for t, cs in cols.items():
        con.execute(f"CREATE TABLE {t} ({', '.join(cs)})")
        rows = [[r.get(c) for c in cs] for r in data.get(t, [])]
        con.executemany(f"INSERT INTO {t} VALUES ({', '.join('?' * len(cs))})", rows)
    return con

def schema_text(con):
    out = []
    for t, note in TABLES.items():
        cs = [c[1] for c in con.execute(f"PRAGMA table_info({t})")]
        n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        sample = con.execute(f"SELECT * FROM {t} LIMIT 3").fetchall()
        vals = ""
        if t == "requirements":
            for c in ("category", "source", "brand", "country"):
                vals += f"\n  {c} values: " + ", ".join(v for (v,) in con.execute(f"SELECT DISTINCT {c} FROM requirements WHERE {c} IS NOT NULL ORDER BY 1") if v)
        out.append(f"TABLE {t} ({n} rows) -- {note}\n  columns: {', '.join(cs)}{vals}\n  sample rows: {sample}")
    return "\n".join(out)

def system_prompt(con, today):
    return f"""You write SQLite for Buyer Tracker, the CRM of a mobile phone and computer parts trading company in India (Delhi and Mumbai).
Sales reps save buyers (who WANT products) and sellers (who HAVE stock). The company also scrapes buy and sell posts from gsmExchange and Kadorf.
Write ONE SQLite SELECT that answers the question. Today is {today}. The user may write in English or Hinglish (chahiye = wants, maal hai / stock hai = has stock, kitne = how many, se = from).
Rules:
- Buyers = requirements.side = 'BUY'; sellers / stock / suppliers = side = 'SELL'.
- Match products loosely: LOWER(model) LIKE '%iphone 16%' (also matches storage variants). Brands: brand = 'Samsung'. Cities: LOWER(city) LIKE '%mumbai%'. Dubai / UAE = country 'United Arab Emirates' OR city LIKE '%dubai%'.
- "Match buyers and sellers" / "who can supply my buyers" = self-join requirements b (BUY) and s (SELL) on the same product (compare LOWER(b.model) and LOWER(s.model) with LIKE in both directions, or same brand + model words). Show buyer person, buyer city, qty wanted, seller person, seller city, qty available, seller price.
- Price filters use price_inr. Show prices with currency (price, currency) unless comparing.
- Lists of people: include person, company, city, model, qty, price, currency, source, owner, and ALWAYS include contact_id and listing_id as the last two columns (the app uses them to open the record, it hides them).
- Readable column aliases (buyer, seller, pieces, best_price). LIMIT 50 unless counting or grouping. Order lists by posted_at DESC unless asked otherwise.
- SELECT or WITH only.

{schema_text(con)}

Reply with JSON only: {{"sql": "...", "explanation": "one plain-English sentence on what you looked for"}}"""

def gemini(contents, system, json_mode=True):
    last = None
    for model in MODELS:
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                "generationConfig": {"temperature": 0.1, "thinkingConfig": {"thinkingLevel": "low"} if model.startswith("gemini-3") else {"thinkingBudget": 0},
                                     **({"responseMimeType": "application/json"} if json_mode else {})}}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
            req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": KEY})
            try:
                with urllib.request.urlopen(req, timeout=25) as r:
                    data = json.load(r)
                return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
            except urllib.error.HTTPError as e:
                last = e.code; print("gemini", model, e.code, e.read()[:200], flush=True)
                if e.code in (429, 500, 503) and attempt == 0:
                    time.sleep(2); continue
                break
            except Exception as e:
                last = f"timeout ({model})"; print("gemini", model, e, flush=True); break
    raise RuntimeError("The AI quota is used up for today." if last == 429 else f"AI service error {last}")

WRITE = re.compile(r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|pragma|vacuum)\b", re.I)

def run_sql(con, sql):
    s = sql.strip().rstrip(";").strip()
    if ";" in s or not re.match(r"^(select|with)\b", s, re.I) or WRITE.search(re.sub(r"'[^']*'", "", s)):
        raise ValueError("Only one read-only SELECT query is allowed.")
    cur = con.execute(s)
    return [c[0] for c in cur.description], cur.fetchmany(500)

def ask(question, history, data, today):
    con = build_db(data)
    system = system_prompt(con, today)
    contents = []
    for h in history[-3:]:  # follow-ups like "only in Mumbai"
        contents += [{"role": "user", "parts": [{"text": h["q"]}]}, {"role": "model", "parts": [{"text": json.dumps({"sql": h["sql"]})}]}]
    contents.append({"role": "user", "parts": [{"text": question}]})
    t0, plan, err = time.time(), None, None
    for _ in range(2):
        raw = gemini(contents, system)
        plan, _ = json.JSONDecoder().raw_decode(raw[raw.find("{"):])
        try:
            cols, rows = run_sql(con, plan["sql"]); break
        except Exception as e:
            err = str(e)
            contents += [{"role": "model", "parts": [{"text": json.dumps(plan)}]},
                         {"role": "user", "parts": [{"text": f"That query failed: {err}. Fix it and reply with the same JSON."}]}]
    else:
        return {"error": f"Could not answer that: {err}", "sql": plan.get("sql") if plan else ""}
    hide = {"contact_id", "listing_id"}
    vis = [i for i, c in enumerate(cols) if c not in hide]
    preview = [{cols[i]: r[i] for i in vis} for r in rows[:30]]
    answer = gemini([{"role": "user", "parts": [{"text": f"Question: {question}\nResult ({len(rows)} rows, first 30 shown): {json.dumps(preview, default=str)}"}]}],
                    "You answer a sales manager at a phone and computer parts trading company. Give the direct answer in 1-2 short plain English sentences with the key names and numbers "
                    "(how many, who, best price). Use ₹ with Indian grouping for INR. No markdown, no SQL talk, never say 'rows'. If nothing was found, say so and suggest one simpler question.", json_mode=False)
    return {"answer": answer.strip(), "sql": plan["sql"], "explanation": plan.get("explanation", ""), "columns": cols, "rows": rows,
            "ms": round((time.time() - t0) * 1000)}

class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            res = ask(body["question"], body.get("history", []), body.get("data", {}), body.get("today", time.strftime("%Y-%m-%d")))
        except Exception as e:
            res = {"error": str(e)}
        b = json.dumps(res, default=str).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
