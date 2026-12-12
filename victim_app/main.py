import json
from fastapi import FastAPI, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from database import engine, redis_client, Base, get_db
from models import Listing, Order, Payment

# Create any tables that don't exist yet.
Base.metadata.create_all(engine)

app = FastAPI(title="Shopfront API")


# ---------- Request bodies (what the client sends us) ----------

class OrderRequest(BaseModel):
    listing_id: int
    quantity: int


class PaymentRequest(BaseModel):
    order_id: int


# ---------- Helpers ----------

def listing_to_dict(listing):
    """Turn a Listing row into a plain dictionary we can return or cache."""
    return {
        "id": listing.id,
        "title": listing.title,
        "price_cents": listing.price_cents,
        "stock": listing.stock,
    }


def order_to_dict(order):
    return {
        "id": order.id,
        "listing_id": order.listing_id,
        "quantity": order.quantity,
        "total_cents": order.total_cents,
        "status": order.status,
    }


def charge_card(amount_cents):
    """Pretend payment provider. Always succeeds for now.
    Later we'll add a switch that makes it slow or fail."""
    return True


# ---------- Endpoints ----------

@app.get("/health")
def health():
    """Check that the database and Redis are both reachable."""
    database_ok = False
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        database_ok = True
    except Exception as error:
        print("Database check failed:", error)

    redis_ok = False
    try:
        redis_client.ping()
        redis_ok = True
    except Exception as error:
        print("Redis check failed:", error)

    if database_ok and redis_ok:
        status = "ok"
    else:
        status = "degraded"

    return {"status": status, "database": database_ok, "redis": redis_ok}


@app.get("/listings")
def search_listings(search: str = "", db: Session = Depends(get_db)):
    """Search listings by title. Results are cached in Redis for 60 seconds."""
    cache_key = f"listings:search:{search.lower()}"

    # 1. Try the cache first.
    cached = redis_client.get(cache_key)
    if cached is not None:
        return {"source": "cache", "listings": json.loads(cached)}

    # 2. Not in the cache, so ask the database.
    query = select(Listing).where(Listing.title.ilike(f"%{search}%"))
    listings = db.scalars(query).all()
    results = [listing_to_dict(listing) for listing in listings]

    # 3. Save the result in the cache for 60 seconds.
    redis_client.set(cache_key, json.dumps(results), ex=60)

    return {"source": "database", "listings": results}


@app.get("/listings/{listing_id}")
def get_listing(listing_id: int, db: Session = Depends(get_db)):
    listing = db.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="Listing not found")
    return listing_to_dict(listing)


@app.post("/orders")
def create_order(request: OrderRequest, db: Session = Depends(get_db)):
    """Place an order and take the items out of stock."""
    listing = db.get(Listing, request.listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="Listing not found")

    if request.quantity <= 0:
        raise HTTPException(status_code=400, detail="Quantity must be at least 1")

    if listing.stock < request.quantity:
        raise HTTPException(status_code=400, detail="Not enough stock")

    # Take the items out of stock and create the order.
    listing.stock = listing.stock - request.quantity
    order = Order(
        listing_id=listing.id,
        quantity=request.quantity,
        total_cents=listing.price_cents * request.quantity,
        status="pending",
    )
    db.add(order)
    db.commit()        # save both changes together
    db.refresh(order)  # reload so we get the new id

    return order_to_dict(order)


@app.get("/orders/{order_id}")
def get_order(order_id: int, db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order_to_dict(order)


@app.post("/payments")
def pay_for_order(request: PaymentRequest, db: Session = Depends(get_db)):
    """Charge the card for an order and mark it as paid."""
    order = db.get(Order, request.order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.status != "pending":
        raise HTTPException(status_code=400, detail=f"Order is already {order.status}")

    succeeded = charge_card(order.total_cents)

    payment = Payment(
        order_id=order.id,
        amount_cents=order.total_cents,
        status="succeeded" if succeeded else "failed",
    )
    db.add(payment)

    if succeeded:
        order.status = "paid"

    db.commit()
    db.refresh(payment)

    return {"payment_id": payment.id, "status": payment.status, "order": order_to_dict(order)}