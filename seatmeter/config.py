import os

DSN = os.environ.get(
    "SEATMETER_DSN",
    "host=localhost dbname=seatmeter user=seatmeter password=seatmeter")
ADMIN_KEY = os.environ.get("SEATMETER_ADMIN_KEY", "dev-admin-key")
