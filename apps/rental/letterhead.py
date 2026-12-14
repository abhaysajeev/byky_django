"""The letterhead of a web invoice / credit-note printout: the station's own
receipt text from its device settings (owner, 14 Dec 2026).

Ported from: RMS_PRINT_INVOICE and RMSCreditNotePrint, which hand the RDLC
layout Header1-4 and Footer1-2 of the station's device settings
(SfaDeviceSetting_History at the bill date). That is how the legacy printed a
different legal entity per emirate, and the "Post Box No ... For Comment ..."
line some stations keep in Header 2.

Every print -- an old invoice too -- reads the station's settings as they are
now (owner, 14 Dec 2026); nothing is copied onto the invoice.
"""

from collections import Counter

from apps.devices.models import DeviceSettings


def _state(branch):
    location = getattr(branch, "location", None)
    return location.state if location is not None and location.state_id else None


def _emirate_name(company, state):
    """The company name most of this company's stations in `state` print, for
    a station whose Additional Header 1 is blank. Ties go alphabetically, so
    the answer never flips between prints."""
    if state is None:
        return ""
    names = Counter(
        name.strip() for name in DeviceSettings.objects.filter(
            company=company, is_active=True, branch__location__state=state,
        ).exclude(additional_header_1="").values_list("additional_header_1", flat=True) if name.strip()
    )
    if not names:
        return ""
    return min(names.items(), key=lambda item: (-item[1], item[0]))[0]


def letterhead(branch, company, fallback_name):
    """{company_lines, station, place, footer_1, footer_2} for `branch`'s
    printouts. `fallback_name` is used only when neither the station nor any
    station in its emirate names the company."""
    settings = DeviceSettings.objects.filter(branch=branch, is_active=True).first()
    state = _state(branch)
    first = (settings.additional_header_1.strip() if settings else "") \
        or _emirate_name(company, state) or fallback_name
    second = settings.additional_header_2.strip() if settings else ""
    return {
        "company_lines": [line for line in (first, second) if line],
        "station": (settings.header_1.strip() if settings else "") or branch.name,
        "place": (settings.header_2.strip() if settings else "") or (state.name if state else ""),
        "footer_1": settings.footer_1.strip() if settings else "",
        "footer_2": settings.footer_2_arabic.strip() if settings else "",
    }
