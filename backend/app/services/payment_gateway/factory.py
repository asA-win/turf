from app.core.config import settings
from app.services.payment_gateway.base import PaymentGatewayProvider
from app.services.payment_gateway.razorpay_gateway import RazorpayGateway
from app.services.payment_gateway.simulated_gateway import SimulatedTestGateway


def get_payment_gateway() -> PaymentGatewayProvider:
    """
    Return RazorpayGateway when credentials are configured or in production.
    In non-production environments with ALLOW_TEST_PAYMENT_SIMULATION=true and
    missing Razorpay credentials, return SimulatedTestGateway for client testing.
    """
    rzp = RazorpayGateway()
    if rzp.is_configured() or settings.is_production():
        return rzp
    if settings.ALLOW_TEST_PAYMENT_SIMULATION:
        return SimulatedTestGateway()
    return rzp
