import uuid
from fastapi.testclient import TestClient

from main import app
from database import SessionLocal
from models import Listing

# TestClient sends requests straight into the app, without starting a real server.
client = TestClient(app)


def make_listing(stock, price_cents):
    """Create a fresh listing just for one test, and return its id and title."""
    # A random word in the title, so each test's search is unique
    # and never hits an old cached result.
    unique_word = uuid.uuid4().hex[:8]
    title = f"Test lamp {unique_word}"

    db = SessionLocal()
    listing = Listing(title=title, price_cents=price_cents, stock=stock)
    db.add(listing)
    db.commit()
    db.refresh(listing)
    listing_id = listing.id
    db.close()

    return listing_id, unique_word


def test_health_is_ok():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_order_total_and_stock_are_right():
    listing_id, _ = make_listing(stock=5, price_cents=1000)

    response = client.post("/orders", json={"listing_id": listing_id, "quantity": 2})
    assert response.status_code == 200
    assert response.json()["total_cents"] == 2200   # 2 x $10.00, plus 10% tax
    assert response.json()["status"] == "pending"

    listing = client.get(f"/listings/{listing_id}").json()
    assert listing["stock"] == 3                     # 5 - 2


def test_cannot_order_more_than_stock():
    listing_id, _ = make_listing(stock=1, price_cents=1000)

    response = client.post("/orders", json={"listing_id": listing_id, "quantity": 5})
    assert response.status_code == 400


def test_payment_marks_order_paid_once():
    listing_id, _ = make_listing(stock=5, price_cents=2500)
    order_id = client.post("/orders", json={"listing_id": listing_id, "quantity": 1}).json()["id"]

    first = client.post("/payments", json={"order_id": order_id})
    assert first.status_code == 200
    assert first.json()["status"] == "succeeded"
    assert first.json()["order"]["status"] == "paid"

    # Paying the same order twice must be refused.
    second = client.post("/payments", json={"order_id": order_id})
    assert second.status_code == 400


def test_search_uses_cache_the_second_time():
    _, unique_word = make_listing(stock=5, price_cents=1000)

    first = client.get("/listings", params={"search": unique_word})
    assert first.json()["source"] == "database"
    assert len(first.json()["listings"]) == 1

    second = client.get("/listings", params={"search": unique_word})
    assert second.json()["source"] == "cache"


def test_sales_tax_is_added_to_orders():
    listing_id, _ = make_listing(stock=10, price_cents=1000)

    response = client.post("/orders", json={"listing_id": listing_id, "quantity": 1})
    assert response.status_code == 200
    assert response.json()["total_cents"] == 1100   # $10.00 plus 10% tax