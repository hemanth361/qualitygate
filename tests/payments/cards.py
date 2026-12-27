"""Sandbox cards: each one makes the payments service fail in one specific way."""
# Stripe's published decline numbers.
DECLINES = {
    "4000000000000002": "generic_decline",
    "4000000000009995": "insufficient_funds",
    "4000000000000069": "expired_card",
}
# Numbers this sandbox defines itself.
SLOW_PROCESSING = "4000990000000010"        # takes 0.8 s to decide
OUTAGE_ONCE = "4000990000000028"            # first request 503, then works
OUTAGE = "4000990000000036"                 # always 503, never charged
RESPONSE_LOST_ONCE = "4000990000000044"     # charged, but the first response times out
RESPONSE_LOST = "4000990000000051"          # charged, every response times out, webhook 3 s later
DECLINE_LOST = "4000990000000069"           # declined, every response times out, webhook 3 s later
RESPONSE_AND_WEBHOOK_LOST = "4000990000000077"  # charged, and nobody is ever told
REQUEST_LOST = "4000990000000085"           # every request times out before a charge is made
