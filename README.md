# Aurora Store

A small e-commerce storefront built with Django 5.1 — product catalog, session-backed
shopping cart, and a transactional checkout that snapshots prices and decrements
inventory atomically. The same store is also available as a REST API built with
Django REST Framework.

## Features

- **Catalog** — categories, slug-based URLs, keyword search across name and description,
  pagination, and a related-products panel. A custom `ProductQuerySet` exposes
  `.available()` and `.search()` so view code stays thin.
- **Cart** — stored in the session, so no login is needed to shop. Line prices are
  captured when the item is added, and quantities are capped at available stock.
  A context processor keeps the header badge in sync on every page.
- **Checkout** — `place_order()` runs inside `transaction.atomic`, locks the affected
  products with `select_for_update()`, re-validates stock, writes `OrderItem` rows with
  `bulk_create`, decrements inventory, and clears the cart. If any line is short,
  the whole order rolls back and nothing is written.
- **Admin** — inventory management with inline order items, editable price/stock
  columns, and `list_select_related` to avoid N+1 queries.
- **REST API** — JWT auth, product search/filtering, checkout, per-user order
  history, staff-only management, rate limiting and Swagger docs.
- **Tests** — 57 tests covering model properties, queryset filters, cart arithmetic,
  view responses, the checkout rollback path, and API permissions.

## Layout

```
config/     project settings and root URLconf
catalog/    Category + Product models, catalog views, seed_catalog command
cart/       session Cart class, add/remove/update views, context processor
orders/     Order + OrderItem models, checkout form, order services
api/        DRF serializers, viewsets, permissions, filters and API tests
templates/  base layout plus per-app templates
static/css/ single stylesheet
```

The checkout logic lives in `orders/services.py` rather than the view, so the
transactional behaviour can be tested without going through HTTP.

## API

Interactive docs are at http://127.0.0.1:8000/api/docs/.

| Endpoint (under `/api/`) | Who | Purpose |
|---|---|---|
| `POST auth/register/`, `auth/token/`, `auth/token/refresh/` | anyone | create an account, get and refresh JWTs |
| `GET categories/`, `products/` | anyone | browse; `?search=`, `?category=`, `?min_price=`, `?max_price=`, `?ordering=` |
| `POST/PATCH/DELETE products/` | staff | manage products; delete deactivates so order history survives |
| `POST orders/` | signed in | checkout; returns `409` if stock is short |
| `GET orders/`, `orders/{reference}/` | signed in | your own orders (staff see all) |
| `POST orders/{reference}/status/` | staff | `PENDING → PAID → SHIPPED`, or cancel before shipping (restocks) |

```json
POST /api/orders/          Authorization: Bearer <access token>
{"first_name": "Test", "last_name": "Buyer", "email": "buyer@example.com",
 "address": "12 Example Road", "city": "Karachi", "postal_code": "75500",
 "items": [{"product": "<product-slug>", "quantity": 1}]}
```

## Running it

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe manage.py migrate
.venv/Scripts/python.exe manage.py seed_catalog
.venv/Scripts/python.exe manage.py runserver
```

Then open http://127.0.0.1:8000/. Use `seed_catalog --flush` to reset the demo data.

For the admin at `/admin/`, create a superuser first:

```bash
.venv/Scripts/python.exe manage.py createsuperuser
```

## Tests

```bash
.venv/Scripts/python.exe manage.py test
```

## Notes

This is a portfolio project. It runs on SQLite, which ignores `select_for_update()`
(row locking takes effect on a database such as PostgreSQL), with `DEBUG = True` and a placeholder
`SECRET_KEY`, and it has no payment integration — checkout records an order at status
`PENDING` and stops there. Before deploying anything like it, move the secret key and
database settings into the environment, turn `DEBUG` off, and set the secure-cookie
flags that `manage.py check --deploy` lists.
