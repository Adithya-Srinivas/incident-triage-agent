from database import SessionLocal, Base, engine
from models import Listing

Base.metadata.create_all(engine)

SAMPLE_LISTINGS = [
    ("Wooden dining chair", 4999, 20),
    ("Office chair with wheels", 12900, 8),
    ("Oak coffee table", 18900, 5),
    ("Standing desk", 45900, 3),
    ("Bookshelf, 5 shelves", 8900, 12),
    ("Desk lamp", 2999, 30),
    ("Bean bag", 7900, 10),
    ("Bar stool", 5900, 15),
    ("Bedside table", 6900, 9),
    ("Floor lamp", 9900, 6),
]

db = SessionLocal()

# Only add listings if the table is empty, so running this twice is safe.
if db.query(Listing).count() == 0:
    for title, price_cents, stock in SAMPLE_LISTINGS:
        db.add(Listing(title=title, price_cents=price_cents, stock=stock))
    db.commit()
    print(f"Added {len(SAMPLE_LISTINGS)} listings.")
else:
    print("Listings already exist, nothing added.")

db.close()