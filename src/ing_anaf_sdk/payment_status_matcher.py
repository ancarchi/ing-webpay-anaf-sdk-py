"""Provider-neutral matcher contracts; matching implementation lives in the ING module."""
from typing import Literal,TypedDict,Protocol,Union

class ExpectedPaymentStatus(TypedDict):
    externalOrderId: str
    amountMinor: int
    currency: Literal["RON","EUR"]

class ProviderPaymentObservation(TypedDict):
    provider: Literal["ing_webpay"]
    requestedExternalOrderId: str
    providerOrderNumber: str
    providerStatus: Literal[2]
    amountMinor: int
    depositedAmountMinor: int
    currency: Literal["RON","EUR"]

class MatchedSuccess(TypedDict):
    status: Literal["matched_success"]
    observation: ProviderPaymentObservation

class Pending(TypedDict):
    status: Literal["pending"]
    providerStatus: Literal[0,1,5]

class NotPaid(TypedDict):
    status: Literal["not_paid"]
    providerStatus: Literal[3,4,6]

class ProviderError(TypedDict):
    status: Literal["provider_error"]
    errorCode: int

class Mismatch(TypedDict):
    status: Literal["mismatch"]
    reason: Literal["amount","deposit_amount","currency"]

class InvalidResponse(TypedDict):
    status: Literal["invalid_response"]

class InvalidExpectedPayment(TypedDict):
    status: Literal["invalid_expected_payment"]

PaymentStatusMatchResult=Union[MatchedSuccess,Pending,NotPaid,ProviderError,Mismatch,InvalidResponse,InvalidExpectedPayment]

class PaymentStatusMatcherInput(TypedDict):
    expected: ExpectedPaymentStatus
    response: object

class PaymentStatusMatcher(Protocol):
    def match(self,input: PaymentStatusMatcherInput)->PaymentStatusMatchResult: ...
