import os
import sqlite3
import textwrap
from contextlib import contextmanager
from datetime import datetime, date, timedelta
from uuid import uuid4

import streamlit as st

# =========================
# Config
# =========================
st.set_page_config(page_title="PyMovie Booking", page_icon="🎬", layout="wide")
ADMIN_PASSWORD = os.getenv("MOVIE_ADMIN_PASSWORD", "admin123")  # set MOVIE_ADMIN_PASSWORD to override
DB_PATH = "movie_booking.db"

ROWS = list("ABCDEFGH")         # 8 rows
COLS = list(range(1, 13))       # 12 seats per row => 96 seats/screen
DEFAULT_PRICE = 250.0           # INR
CURRENCY = "₹"

# =========================
# DB Helpers
# =========================
@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
    finally:
        conn.close()

def init_db():
    with db() as conn:
        c = conn.cursor()
        c.executescript("""
        CREATE TABLE IF NOT EXISTS movies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            duration_min INTEGER,
            rating TEXT
        );

        CREATE TABLE IF NOT EXISTS shows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            movie_id INTEGER NOT NULL,
            show_date TEXT NOT NULL,   -- YYYY-MM-DD
            show_time TEXT NOT NULL,   -- HH:MM
            screen TEXT NOT NULL,
            price REAL NOT NULL DEFAULT 250.0,
            FOREIGN KEY(movie_id) REFERENCES movies(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS seats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            show_id INTEGER NOT NULL,
            seat_label TEXT NOT NULL,
            booked INTEGER NOT NULL DEFAULT 0,
            booked_at TEXT,
            UNIQUE(show_id, seat_label),
            FOREIGN KEY(show_id) REFERENCES shows(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            show_id INTEGER NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            seats TEXT NOT NULL,               -- comma-separated labels
            total REAL NOT NULL,
            code TEXT NOT NULL UNIQUE,         -- booking code
            created_at TEXT NOT NULL,
            FOREIGN KEY(show_id) REFERENCES shows(id) ON DELETE CASCADE
        );
        """)
        conn.commit()

def seed_demo():
    with db() as conn:
        c = conn.cursor()
        # If no movies, add demo content
        count = c.execute("SELECT COUNT(*) FROM movies;").fetchone()[0]
        if count == 0:
            movies = [
                ("Coolie Power House", 128, "U/A"),
                ("War 2", 112, "U"),
                ("Saanam Teri Kasam", 134, "U/A"),
            ]
            c.executemany("INSERT INTO movies (title, duration_min, rating) VALUES (?, ?, ?);", movies)

            # Create three days of shows for each movie
            movie_rows = c.execute("SELECT id FROM movies;").fetchall()
            today = date.today()
            show_times = ["11:00", "14:30", "18:15", "21:00"]
            for (mid,) in movie_rows:
                for d in range(3):
                    dstr = (today + timedelta(days=d)).isoformat()
                    for t in show_times:
                        c.execute(
                            "INSERT INTO shows (movie_id, show_date, show_time, screen, price) VALUES (?, ?, ?, ?, ?);",
                            (mid, dstr, t, f"Screen-{(mid % 3) + 1}", DEFAULT_PRICE)
                        )
                        show_id = c.lastrowid
                        # generate seats
                        seats = [(show_id, f"{r}{c}") for r in ROWS for c in COLS]
                        c.executemany("INSERT INTO seats (show_id, seat_label) VALUES (?, ?);", seats)
            conn.commit()

def fetch_all(query, params=()):
    with db() as conn:
        return conn.execute(query, params).fetchall()

def fetch_one(query, params=()):
    with db() as conn:
        return conn.execute(query, params).fetchone()

def execute(query, params=()):
    with db() as conn:
        conn.execute(query, params)
        conn.commit()

# Transactional booking: verify and lock seats
def create_booking(show_id, customer_name, phone, selected_seats):
    if not selected_seats:
        return None, "No seats selected."

    with db() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE;")  # lock for transaction safety
            # check availability
            q = f"""
                SELECT seat_label, booked FROM seats
                WHERE show_id=? AND seat_label IN ({','.join('?'*len(selected_seats))});
            """
            rows = conn.execute(q, (show_id, *selected_seats)).fetchall()
            if len(rows) != len(selected_seats):
                conn.execute("ROLLBACK;")
                return None, "One or more seats do not exist."

            already = [lbl for (lbl, b) in rows if b == 1]
            if already:
                conn.execute("ROLLBACK;")
                return None, f"Seats already booked: {', '.join(already)}"

            # mark as booked
            conn.executemany(
                "UPDATE seats SET booked=1, booked_at=? WHERE show_id=? AND seat_label=?;",
                [(datetime.utcnow().isoformat(), show_id, s) for s in selected_seats]
            )

            total = (fetch_one("SELECT price FROM shows WHERE id=?;", (show_id,))[0]) * len(selected_seats)
            code = str(uuid4())[:8].upper()
            conn.execute(
                "INSERT INTO bookings (show_id, customer_name, phone, seats, total, code, created_at) VALUES (?, ?, ?, ?, ?, ?, ?);",
                (show_id, customer_name, phone, ",".join(selected_seats), total, code, datetime.utcnow().isoformat())
            )
            conn.execute("COMMIT;")
            return {"code": code, "total": total}, None
        except sqlite3.Error as e:
            conn.execute("ROLLBACK;")
            return None, f"DB error: {e}"

# =========================
# UI Helpers
# =========================
def title_box():
    st.markdown("## 🎬 InduSTREE Booking")
    st.caption("A complete movie ticketing app built in python.")

def movie_picker():
    movies = fetch_all("SELECT id, title, duration_min, rating FROM movies ORDER BY title;")
    if not movies:
        st.info("No movies yet. Ask admin to add some.")
        return None

    labels = {m[0]: f"{m[1]}  •  {m[2]} min  •  {m[3]}" for m in movies}
    choice = st.selectbox("Select a movie", options=[m[0] for m in movies], format_func=lambda x: labels[x])
    return choice

def date_picker(movie_id):
    dates = fetch_all("SELECT DISTINCT show_date FROM shows WHERE movie_id=? ORDER BY show_date;", (movie_id,))
    if not dates:
        st.info("No shows for this movie.")
        return None
    date_opts = [d[0] for d in dates]
    choice = st.selectbox("Select a date", options=date_opts, index=0)
    return choice

def showtime_picker(movie_id, show_date):
    shows = fetch_all("""SELECT id, show_time, screen, price
                         FROM shows
                         WHERE movie_id=? AND show_date=?
                         ORDER BY show_time;""", (movie_id, show_date))
    if not shows:
        st.info("No showtimes on this date.")
        return None
    labels = {s[0]: f"{s[1]}  •  {s[2]}  •  {CURRENCY}{int(s[3])}" for s in shows}
    choice = st.radio("Pick a showtime", options=[s[0] for s in shows], format_func=lambda x: labels[x], horizontal=True)
    return choice

def seat_map(show_id):
    # Build a visual table (read-only) + multiselect for actual selection
    seats = fetch_all("SELECT seat_label, booked FROM seats WHERE show_id=? ORDER BY seat_label;", (show_id,))
    status = {lbl: b for (lbl, b) in seats}
    # Pretty grid text
    grid_lines = []
    for r in ROWS:
        row_labels = [f"{r}{c}" for c in COLS]
        row_text = "  ".join([f"[{'X' if status.get(lbl,1)==1 else ' '}]{lbl}" for lbl in row_labels])
        grid_lines.append(row_text)
    st.text("Legend: [X]=Booked, [ ]=Available")
    st.code("\n".join(grid_lines), language="text")

    available = [lbl for (lbl, b) in seats if b == 0]
    picked = st.multiselect("Choose your seats", options=available)
    return picked, len(available)

def receipt_view(code):
    b = fetch_one("""
        SELECT b.code, b.seats, b.total, b.created_at, s.show_date, s.show_time, s.screen, m.title
        FROM bookings b
        JOIN shows s ON s.id = b.show_id
        JOIN movies m ON m.id = s.movie_id
        WHERE b.code=?;
    """, (code,))
    if not b:
        st.warning("No booking found for that code.")
        return
    st.success("Booking Confirmed!")
    st.subheader("🎟️ Your E-Ticket")
    st.write(f"**Code:** {b[0]}")
    st.write(f"**Movie:** {b[7]}")
    st.write(f"**Show:** {b[4]} at {b[5]}  •  {b[6]}")
    st.write(f"**Seats:** {b[1]}")
    st.write(f"**Paid:** {CURRENCY}{int(b[2])}")
    st.caption(f"Issued at (UTC): {b[3]}")

# =========================
# Admin
# =========================
def admin_panel():
    st.subheader("Admin")
    pw = st.text_input("Password", type="password")
    if pw != ADMIN_PASSWORD:
        st.info("Enter admin password to proceed.")
        return

    st.success("Admin authenticated.")

    st.markdown("### Add Movie")
    with st.form("add_movie"):
        col1, col2, col3 = st.columns(3)
        with col1:
            title = st.text_input("Title")
        with col2:
            duration = st.number_input("Duration (min)", min_value=30, max_value=300, value=120, step=5)
        with col3:
            rating = st.text_input("Rating", value="U/A")
        add = st.form_submit_button("Add Movie")
        if add:
            if not title.strip():
                st.error("Title required.")
            else:
                execute("INSERT INTO movies (title, duration_min, rating) VALUES (?, ?, ?);",
                        (title.strip(), int(duration), rating.strip() or "U/A"))
                st.success(f"Added movie: {title}")

    st.markdown("---")
    st.markdown("### Add Show")
    movies = fetch_all("SELECT id, title FROM movies ORDER BY title;")
    if not movies:
        st.info("Add a movie first.")
        return
    mid = st.selectbox("Movie", options=[m[0] for m in movies], format_func=lambda x: [m[1] for m in movies if m[0]==x][0])
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        d = st.date_input("Show Date", value=date.today())
    with c2:
        t = st.time_input("Show Time")
    with c3:
        screen = st.text_input("Screen", value="Screen-1")
    with c4:
        price = st.number_input("Price", min_value=50.0, max_value=2000.0, value=DEFAULT_PRICE, step=10.0)

    if st.button("Create Show (with seats)"):
        show_date = d.isoformat()
        show_time = t.strftime("%H:%M")
        execute("INSERT INTO shows (movie_id, show_date, show_time, screen, price) VALUES (?, ?, ?, ?, ?);",
                (mid, show_date, show_time, screen.strip() or "Screen-1", float(price)))
        # fetch last show id
        sid = fetch_one("SELECT id FROM shows ORDER BY id DESC LIMIT 1;")[0]
        # create seats
        with db() as conn:
            conn.executemany(
                "INSERT INTO seats (show_id, seat_label) VALUES (?, ?);",
                [(sid, f"{r}{c}") for r in ROWS for c in COLS]
            )
            conn.commit()
        st.success(f"Show created for {show_date} {show_time} with {len(ROWS)*len(COLS)} seats.")

    st.markdown("---")
    st.markdown("### Data Peek")
    with st.expander("Movies"):
        st.table(fetch_all("SELECT id, title, duration_min, rating FROM movies;"))
    with st.expander("Shows (latest 20)"):
        st.table(fetch_all("SELECT id, movie_id, show_date, show_time, screen, price FROM shows ORDER BY id DESC LIMIT 20;"))
    with st.expander("Recent Bookings (latest 20)"):
        rows = fetch_all("""
            SELECT b.id, b.code, m.title, s.show_date, s.show_time, s.screen, b.seats, b.total, b.created_at
            FROM bookings b
            JOIN shows s ON s.id = b.show_id
            JOIN movies m ON m.id = s.movie_id
            ORDER BY b.id DESC LIMIT 20;
        """)
        st.table(rows)

# =========================
# Main Pages
# =========================
def page_book():
    st.subheader("Book Tickets")
    movie_id = movie_picker()
    if not movie_id: return
    d = date_picker(movie_id)
    if not d: return
    show_id = showtime_picker(movie_id, d)
    if not show_id: return

    st.markdown("#### Pick Seats")
    selected, available_count = seat_map(show_id)

    info = fetch_one("""
        SELECT m.title, s.show_date, s.show_time, s.screen, s.price
        FROM shows s
        JOIN movies m ON m.id = s.movie_id
        WHERE s.id=?;
    """, (show_id,))
    if info:
        title, sd, stime, screen, price = info
        st.info(f"**{title}** • {sd} at {stime} • {screen} • Price per seat: {CURRENCY}{int(price)} • Available: {available_count}")

    with st.form("confirm_booking"):
        col1, col2 = st.columns(2)
        with col1:
            name = st.text_input("Your Name")
        with col2:
            phone = st.text_input("Phone")
        confirm = st.form_submit_button("Confirm Booking")
        if confirm:
            if not name.strip() or not phone.strip():
                st.error("Name and phone are required.")
            elif not selected:
                st.error("Select at least one seat.")
            else:
                result, err = create_booking(show_id, name.strip(), phone.strip(), selected)
                if err:
                    st.error(err)
                else:
                    st.success(f"Booked {len(selected)} seats successfully! Code: {result['code']}")
                    st.toast("Booking created.", icon="✅")
                    with st.expander("View E-Ticket"):
                        receipt_view(result["code"])

def page_my_bookings():
    st.subheader("My Bookings")
    mode = st.radio("Find by:", options=["Phone", "Booking Code"], horizontal=True)
    if mode == "Phone":
        phone = st.text_input("Enter your phone number")
        if st.button("Search"):
            rows = fetch_all("""
                SELECT b.code, m.title, s.show_date, s.show_time, s.screen, b.seats, b.total
                FROM bookings b
                JOIN shows s ON s.id = b.show_id
                JOIN movies m ON m.id = s.movie_id
                WHERE b.phone=?
                ORDER BY b.id DESC;
            """, (phone,))
            if rows:
                st.success(f"Found {len(rows)} booking(s).")
                for r in rows:
                    st.markdown(textwrap.dedent(f"""
                    **{r[1]}** • {r[2]} {r[3]} • {r[4]}  
                    Seats: `{r[5]}` • Paid: {CURRENCY}{int(r[6])} • Code: `{r[0]}`
                    """).strip())
            else:
                st.warning("No bookings for that phone.")
    else:
        code = st.text_input("Enter booking code").upper()
        if st.button("Show Ticket"):
            receipt_view(code)

# =========================
# App Entry
# =========================
def main():
    init_db()
    seed_demo()

    title_box()
    tab = st.tabs(["🎟️ Book", "🧾 My Bookings", "🛠️ Admin"])
    with tab[0]:
        page_book()
    with tab[1]:
        page_my_bookings()
    with tab[2]:
        admin_panel()

if __name__ == "__main__":
    main()
