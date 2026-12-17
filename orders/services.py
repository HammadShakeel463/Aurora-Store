from django.db import transaction
from django.db.models import F

from catalog.models import Product

from .models import Order, OrderItem


class OutOfStock(Exception):
    """Raised when inventory moved underneath the shopper mid-checkout."""

    def __init__(self, product_name, available):
        self.product_name = product_name
        self.available = available
        super().__init__(f"Only {available} left of {product_name}.")


@transaction.atomic
def place_order(order, cart):
    """Persist the order, snapshot line prices and decrement stock atomically.

    Products are locked with select_for_update so two shoppers checking out the
    last unit cannot both succeed.
    """
    lines = list(cart)
    if not lines:
        raise ValueError("Cannot place an order with an empty cart.")

    product_ids = [line["product"].pk for line in lines]
    locked = Product.objects.select_for_update().in_bulk(product_ids)

    for line in lines:
        product = locked[line["product"].pk]
        if product.stock < line["quantity"]:
            raise OutOfStock(product.name, product.stock)

    order.save()

    items = []
    for line in lines:
        product = locked[line["product"].pk]
        product.stock -= line["quantity"]
        product.save(update_fields=["stock"])
        items.append(
            OrderItem(
                order=order,
                product=product,
                price=line["price"],
                quantity=line["quantity"],
            )
        )
    OrderItem.objects.bulk_create(items)

    cart.clear()
    return order


class InvalidStatusChange(Exception):
    """Raised when an order cannot move to the requested status."""


ALLOWED_TRANSITIONS = {
    Order.Status.PENDING: {Order.Status.PAID, Order.Status.CANCELLED},
    Order.Status.PAID: {Order.Status.SHIPPED, Order.Status.CANCELLED},
    Order.Status.SHIPPED: set(),
    Order.Status.CANCELLED: set(),
}


@transaction.atomic
def change_status(order, new_status):
    """Move an order to new_status, returning stock if it is cancelled.

    The order row is locked so two cancellations cannot both restock it.
    """
    locked = Order.objects.select_for_update().get(pk=order.pk)
    if new_status not in ALLOWED_TRANSITIONS[locked.status]:
        raise InvalidStatusChange(
            f"Cannot change status from {locked.status} to {new_status}."
        )
    if new_status == Order.Status.CANCELLED:
        for item in locked.items.all():
            Product.objects.filter(pk=item.product_id).update(
                stock=F("stock") + item.quantity
            )
    locked.status = new_status
    locked.save(update_fields=["status"])
    return locked
