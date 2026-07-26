class PrismError(Exception):
    def __init__(self, status: int, err_type: str, message: str, log_status: str):
        super().__init__(message)
        self.status = status
        self.err_type = err_type
        self.message = message
        self.log_status = log_status


def auth_error():
    return PrismError(401, "authentication_error", "Missing or invalid virtual key", "rejected_auth")


def model_not_allowed(model):
    return PrismError(403, "model_not_allowed",
                      f"Model '{model}' is not on this key's allowlist", "rejected_allowlist")


def not_found(model):
    return PrismError(404, "not_found_error", f"Unknown model or alias '{model}'", "not_found")


def invalid_request(msg):
    return PrismError(400, "invalid_request_error", msg, "rejected_malformed")


def rate_limited():
    return PrismError(429, "rate_limit_exceeded",
                      "Requests-per-minute limit exceeded for this key", "rejected_rate_limit")


def budget_exceeded(budget):
    return PrismError(402, "budget_exceeded",
                      f"Monthly budget of ${budget} exhausted for this key", "rejected_budget")


def upstream_error(msg):
    return PrismError(502, "upstream_error", f"All providers failed: {msg}", "upstream_error")


def error_body(e: PrismError) -> dict:
    return {"error": {"message": e.message, "type": e.err_type, "code": e.err_type}}
