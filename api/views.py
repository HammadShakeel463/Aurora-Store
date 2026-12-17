from django.contrib.auth import get_user_model
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework import filters, generics, mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.views import TokenObtainPairView

from catalog.models import Category, Product
from orders.models import Order
from orders.services import (
    InvalidStatusChange,
    OutOfStock,
    change_status,
    place_order,
)

from .filters import ProductFilter
from .permissions import IsStaffOrReadOnly
from .serializers import (
    CategorySerializer,
    CheckoutSerializer,
    OrderSerializer,
    OrderStatusSerializer,
    ProductSerializer,
    RegisterSerializer,
)


class RegisterView(generics.CreateAPIView):
    queryset = get_user_model().objects.all()
    serializer_class = RegisterSerializer
    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"


class LoginView(TokenObtainPairView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"


class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    lookup_field = "slug"


class ProductViewSet(viewsets.ModelViewSet):
    serializer_class = ProductSerializer
    permission_classes = [IsStaffOrReadOnly]
    lookup_field = "slug"
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_class = ProductFilter
    ordering_fields = ["name", "price", "created_at"]

    def get_queryset(self):
        products = Product.objects.select_related("category").order_by("name", "pk")
        if self.request.user.is_staff:
            return products
        return products.available()

    def perform_destroy(self, instance):
        # Order history points at products (PROTECT), so retire instead of delete.
        instance.is_active = False
        instance.save(update_fields=["is_active", "updated_at"])


class _ApiCart:
    """Gives place_order() the same interface as the session cart."""

    def __init__(self, items):
        self.items = items

    def __iter__(self):
        for item in self.items:
            yield {
                "product": item["product"],
                "quantity": item["quantity"],
                "price": item["product"].price,
            }

    def clear(self):
        self.items = []


class OrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """A customer sees their own orders; staff see all and can change status."""

    serializer_class = OrderSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = "reference"

    def get_queryset(self):
        orders = Order.objects.prefetch_related("items__product")
        if getattr(self, "swagger_fake_view", False):
            return orders.none()
        if self.request.user.is_staff:
            return orders
        return orders.filter(user=self.request.user)

    @extend_schema(request=CheckoutSerializer, responses={201: OrderSerializer})
    def create(self, request):
        serializer = CheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        cart = _ApiCart(data.pop("items"))
        try:
            order = place_order(Order(user=request.user, **data), cart)
        except OutOfStock as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(
            OrderSerializer(self.get_queryset().get(pk=order.pk)).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(request=OrderStatusSerializer, responses=OrderSerializer)
    @action(
        detail=True,
        methods=["post"],
        url_path="status",
        permission_classes=[permissions.IsAdminUser],
    )
    def set_status(self, request, reference=None):
        order = self.get_object()
        serializer = OrderStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            change_status(order, serializer.validated_data["status"])
        except InvalidStatusChange as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(OrderSerializer(self.get_queryset().get(pk=order.pk)).data)
