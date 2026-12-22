"""The report filters, read from the query string -- the same string drives the
page, its JSON and its export, so a link, a refresh and a download all show
the same rows.

A dropdown left on "All" sends nothing. A value that is not a whole number
(or not one of a status filter's choices) is ignored, as "All" -- a report
never fails on a hand-edited URL. The date-time range is company local time:
`from` and `to` are `YYYY-MM-DDTHH:MM` (the browser's datetime-local), `to`
includes its whole minute. Left out: the company's business day when its
Configurations set one (`day_start`, e.g. 04:00 -> yesterday 04:00 to today
03:59, whatever the time now -- owner, 3 Nov 2026), else today 00:00 to 23:59.
"""

import datetime

ID_FILTERS = {
    "state": "State",
    "branch": "Branch",
    "cashier": "Cashier",
    "category": "Category",
    "vehicle_type": "Vehicle Type",
    # One exact vehicle, picked by its number (client, 22 Dec 2026) -- unlike the
    # free-text vehicle_no, it never matches look-alikes (KB 16 -> KB 160..169).
    "vehicle": "Vehicle No",
    "card_type": "Card Type",
    "card_grade": "Card Grade",
    "asset_type": "Asset Type",
    "payment_mode": "Payment Mode",
}
TEXT_FILTERS = {
    "customer": "Customer Name",
    "phone": "Phone No",
    "order_no": "Order No",
    "vehicle_no": "Vehicle No",
    "credit_note_no": "Credit Note No",
    "device": "Device Name",
    "rfid": "RFID Tag No",
    "card_no": "Card Number",
    "asset": "Asset No",
}
CHOICE_FILTERS = {"status": "Status", "discount": "Discount Type"}
# A daily time window on the booking time (owner, 10 Dec 2026): HH:MM, company
# time; both or neither (half a window is ignored); To before From runs past
# midnight. Rent Summary, Consolidated and Rent Details.
TIME_FILTERS = {"time_from": "From Time", "time_to": "To Time"}
TIME_FORMAT = "%H:%M"
# The bill's discount (client, 22 Nov 2026): the invoice's discount_source.
DISCOUNTS = (("none", "No discount"), ("card", "Card discount"), ("manager", "Manager discount"),
             ("card_manager", "Card + manager discount"), ("complimentary", "Complimentary"))


def choices(report, key):
    """A choice filter's (value, label) pairs: the report's own statuses, or
    the shared discount types."""
    return DISCOUNTS if key == "discount" else report.statuses
LABELS = {**ID_FILTERS, **TEXT_FILTERS, **CHOICE_FILTERS, **TIME_FILTERS}
INPUT_FORMAT = "%Y-%m-%dT%H:%M"
SHOWN_FORMAT = "%d/%m/%Y %I:%M %p"


def _whole(value):
    value = (value or "").strip()
    return int(value) if value.isdigit() and int(value) > 0 else None


def _clock(value):
    try:
        return datetime.datetime.strptime((value or "").strip(), TIME_FORMAT).time()
    except ValueError:
        return None


def _moment(value):
    try:
        return datetime.datetime.strptime((value or "").strip(), INPUT_FORMAT)
    except ValueError:
        return None


class Filters:
    """One request's filters for one report: `.get(key)`, `.since` / `.until`
    (aware, [since, until)), and the values the bar shows back."""

    def __init__(self, params, report, zone, now, day_start=None):
        self.report = report
        self.zone = zone
        self.values = {}
        for key in report.filters:
            raw = params.get(key, "")
            if key in ID_FILTERS:
                self.values[key] = _whole(raw)
            elif key in TEXT_FILTERS:
                self.values[key] = raw.strip()[:60]
            elif key in CHOICE_FILTERS:
                self.values[key] = raw if raw in dict(choices(report, key)) else ""
            elif key in TIME_FILTERS:
                clock = _clock(raw)
                self.values[key] = clock.strftime(TIME_FORMAT) if clock else ""
        # The window, only when both ends are given: (from, to) as datetime.time.
        both = self.values.get("time_from") and self.values.get("time_to")
        self.window = (_clock(self.values["time_from"]), _clock(self.values["time_to"])) if both else None
        if not both:
            for key in TIME_FILTERS:
                if key in self.values:
                    self.values[key] = ""
        today = now.astimezone(zone).date()
        if day_start is not None:
            default_end = datetime.datetime.combine(today, day_start) - datetime.timedelta(minutes=1)
            default_start = datetime.datetime.combine(today - datetime.timedelta(days=1), day_start)
        else:
            default_start = datetime.datetime.combine(today, datetime.time.min)
            default_end = datetime.datetime.combine(today, datetime.time(23, 59))
        start = _moment(params.get("from")) or default_start
        end = _moment(params.get("to")) or default_end
        if end < start:
            start, end = end, start
        self.start, self.end = start, end            # naive, company time -- as shown
        self.since = start.replace(tzinfo=zone)
        self.until = (end + datetime.timedelta(minutes=1)).replace(tzinfo=zone)

    def get(self, key):
        return self.values.get(key) or None

    @property
    def any_vehicle(self):
        """A filter that picks vehicles (Rent Details shows only those lines)."""
        return bool(self.get("category") or self.get("vehicle_type") or self.get("vehicle")
                    or self.get("vehicle_no"))

    def query(self):
        """The query string these filters came from, normalised."""
        pairs = []
        if self.report.dated:
            pairs += [("from", self.start.strftime(INPUT_FORMAT)), ("to", self.end.strftime(INPUT_FORMAT))]
        pairs += [(k, str(v)) for k, v in self.values.items() if v]
        return pairs

    def inputs(self):
        """What the filter bar shows back: datetime-local values and the rest."""
        return {"from": self.start.strftime(INPUT_FORMAT), "to": self.end.strftime(INPUT_FORMAT),
                **{k: ("" if v is None else str(v)) for k, v in self.values.items()}}

    def describe(self, names):
        """'From : … To : …' and the applied filters, by name -- the Excel
        header's second row and the page's scope line. `names[key][id]` gives a
        dropdown value's name."""
        parts = []
        for key, value in self.values.items():
            if not value or key in TIME_FILTERS:
                continue
            if key in ID_FILTERS:
                value = names.get(key, {}).get(value, value)
            elif key in CHOICE_FILTERS:
                value = dict(choices(self.report, key)).get(value, value)
            parts.append(f"{LABELS[key]} : {value}")
        if self.window:
            parts.append(f"Time window : {self.values['time_from']} – {self.values['time_to']}")
        return parts

    def period(self):
        return f"From : {self.start.strftime(SHOWN_FORMAT)}    To : {self.end.strftime(SHOWN_FORMAT)}"
