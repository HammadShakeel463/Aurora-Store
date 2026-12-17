from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from rest_framework.test import APITestCase

from catalog.models import Category, Product
from orders.models import Order

User = get_user_model()
PASSWORD = "s3cure-Passphrase!"
ADDRESS = {
    "first_name": "Test",
    "last_name": "Buyer",
    "email": "buyer@example.com",
    "address": "12 Example Road",
    "city": "Karachi",
    "postal_code": "75500",
}


class ApiTestCase(APITestCase):
    def setUp(self):
        cache.clear()  # throttle counters live in the cache
        self.category = Category.objects.create(name="Audio", slug="audio")
        self.headphones = self._product("Headphones", "199.00", 5)
        self.mic = self._product("Mic", "49.00", 2)
        self.alice = User.objects.create_user("alice", password=PASSWORD)
        self.bob = User.objects.create_user("bob", password=PASSWORD)
        self.staff = User.objects.create_user("staff", password=PASSWORD, is_staff=True)

    def _product(self, name, price, stock):
        return Product.objects.create(
            category=self.category,
            name=name,
            slug=name.lower(),
            price=Decimal(price),
            stock=stock,
        )

    def _checkout(self, user, *lines):
        self.client.force_authenticate(user)
        items = [{"product": p.slug, "quantity": q} for p, q in lines]
        return self.client.post(
            reverse("api:order-list"), {**ADDRESS, "items": items}, format="json"
        )


class AuthTests(ApiTestCase):
    def test_register_then_use_the_token(self):
        response = self.client.post(
            reverse("api:register"), {"username": "carol", "password": PASSWORD}
        )
        self.assertEqual(response.status_code, 201)
        self.assertNotIn("password", response.data)

        tokens = self.client.post(
            reverse("api:token"), {"username": "carol", "password": PASSWORD}
        ).data
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        self.assertEqual(self.client.get(reverse("api:order-list")).status_code, 200)

    def test_weak_password_is_rejected(self):
        response = self.client.post(
            reverse("api:register"), {"username": "carol", "password": "123"}
        )
        self.assertEqual(response.status_code, 400)

    def test_orders_need_authentication(self):
        self.assertEqual(self.client.get(reverse("api:order-list")).status_code, 401)

    def test_login_attempts_are_rate_limited(self):
        codes = [
            self.client.post(
                reverse("api:token"), {"username": "alice", "password": "wrong"}
            ).status_code
            for _ in range(11)
        ]
        self.assertEqual(codes[-1], 429)


class ProductTests(ApiTestCase):
    def _slugs(self, query=""):
        response = self.client.get(reverse("api:product-list") + query)
        return [row["slug"] for row in response.data["results"]]

    def test_search_filter_and_ordering(self):
        self.assertEqual(self._slugs("?search=head"), ["headphones"])
        self.assertEqual(self._slugs("?max_price=100"), ["mic"])
        self.assertEqual(self._slugs("?category=nope"), [])
        self.assertEqual(self._slugs("?ordering=price"), ["mic", "headphones"])

    def test_customers_cannot_write(self):
        self.client.force_authenticate(self.alice)
        response = self.client.patch(
            reverse("api:product-detail", args=["mic"]), {"price": "1.00"}
        )
        self.assertEqual(response.status_code, 403)

    def test_staff_can_create_but_not_with_a_negative_price(self):
        self.client.force_authenticate(self.staff)
        payload = {"name": "Amp", "slug": "amp", "category": "audio", "price": "-1"}
        url = reverse("api:product-list")
        self.assertEqual(self.client.post(url, payload).status_code, 400)
        self.assertEqual(
            self.client.post(url, {**payload, "price": "10"}).status_code, 201
        )

    def test_delete_retires_the_product_and_keeps_order_history(self):
        self._checkout(self.alice, (self.mic, 1))
        self.client.force_authenticate(self.staff)
        response = self.client.delete(reverse("api:product-detail", args=["mic"]))
        self.assertEqual(response.status_code, 204)
        self.mic.refresh_from_db()
        self.assertFalse(self.mic.is_active)


class OrderTests(ApiTestCase):
    def test_checkout_snapshots_price_and_takes_stock(self):
        response = self._checkout(self.alice, (self.headphones, 2), (self.mic, 1))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["total"], "447.00")
        self.headphones.refresh_from_db()
        self.assertEqual(self.headphones.stock, 3)
        self.assertEqual(Order.objects.get().user, self.alice)

    def test_short_stock_returns_409_and_writes_nothing(self):
        response = self._checkout(self.alice, (self.headphones, 1), (self.mic, 3))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(Order.objects.count(), 0)
        self.headphones.refresh_from_db()
        self.assertEqual(self.headphones.stock, 5)

    def test_bad_item_lists_are_rejected(self):
        self.assertEqual(self._checkout(self.alice).status_code, 400)
        repeated = self._checkout(self.alice, (self.mic, 1), (self.mic, 1))
        self.assertEqual(repeated.status_code, 400)

    def test_users_cannot_see_each_others_orders(self):
        reference = self._checkout(self.alice, (self.mic, 1)).data["reference"]
        self.client.force_authenticate(self.bob)
        self.assertEqual(self.client.get(reverse("api:order-list")).data["count"], 0)
        detail = reverse("api:order-detail", args=[reference])
        self.assertEqual(self.client.get(detail).status_code, 404)

    def test_only_staff_change_status(self):
        reference = self._checkout(self.alice, (self.mic, 1)).data["reference"]
        url = reverse("api:order-set-status", args=[reference])
        self.assertEqual(self.client.post(url, {"status": "PAID"}).status_code, 403)

    def test_cancelling_restocks_exactly_once(self):
        reference = self._checkout(self.alice, (self.mic, 2)).data["reference"]
        url = reverse("api:order-set-status", args=[reference])
        self.client.force_authenticate(self.staff)

        self.assertEqual(self.client.post(url, {"status": "CANCELLED"}).status_code, 200)
        self.assertEqual(self.client.post(url, {"status": "CANCELLED"}).status_code, 409)
        self.mic.refresh_from_db()
        self.assertEqual(self.mic.stock, 2)

    def test_shipped_orders_cannot_be_cancelled(self):
        reference = self._checkout(self.alice, (self.mic, 1)).data["reference"]
        url = reverse("api:order-set-status", args=[reference])
        self.client.force_authenticate(self.staff)
        self.client.post(url, {"status": "PAID"})
        self.client.post(url, {"status": "SHIPPED"})
        self.assertEqual(self.client.post(url, {"status": "CANCELLED"}).status_code, 409)

    def test_docs_schema_is_served(self):
        self.assertEqual(self.client.get(reverse("api:schema")).status_code, 200)
