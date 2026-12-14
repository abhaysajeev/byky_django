"""Web invoice and credit-note printouts carry the station's own receipt text
from its device settings (owner, 14 Dec 2026, as the legacy
RMS_PRINT_INVOICE printed it): the company name from Additional Header 1/2,
the station from Header 1, the line under it from Header 2, Footer 1/2 at the
bottom. Every print -- an old invoice too -- reads the settings as they are
now. The stored invoice keeps its own company name."""

import pytest

from apps.company.models import Company
from apps.devices.models import DeviceSettings
from apps.rental.models import CreditNote
from apps.rental.tests import test_credit_notes as notes
from apps.rental.views import BYKY_PRINT_NAME, PRINT_LEGAL_NAME
from core.enums import ApprovalStatus

pytestmark = pytest.mark.django_db

call, booking = notes.call, notes.booking
world, token, fresh_throttle, shop = notes.world, notes.token, notes.fresh_throttle, notes.shop
booked, returned, settled, web = notes.booked, notes.returned, notes.settled, notes.web

ABU_DHABI = "BYKY SPORTS AND LEISURE EQUIPMENT TRADING AND RENTAL L.L.C - O.P.C"
PO_BOX = "Post Box No : 22514 UAE , For Comment 0508440556"


def station_settings(branch, **fields):
    """The station's active settings, with these receipt fields."""
    row = DeviceSettings.objects.filter(branch=branch, is_active=True).first()
    if row is None:
        # The prefix is at most 5 characters, whatever the branch id.
        row = DeviceSettings(branch=branch, settings_code=f"S-{branch.pk}", order_no_prefix=f"Q{branch.pk % 10000}",
                             header_1="x", header_2="x", footer_1="x", approval_status=ApprovalStatus.APPROVED)
    for name, value in fields.items():
        setattr(row, name, value)
    row.save()
    return row


def receipts(invoice):
    return (f"/rental/invoice/{invoice.pk}/receipt/", f"/rental/invoice/{invoice.pk}/print/")


def issue_note(web, invoice):
    notes.post(web, f"/rental/credit-note/issue/{invoice.pk}/", {"net_amount": "21.00"})
    note = CreditNote.objects.get()
    return (f"/rental/credit-note/{note.pk}/receipt/", f"/rental/credit-note/{note.pk}/print/")


def test_the_last_resort_name_is_still_byky_s_legal_name():
    assert PRINT_LEGAL_NAME == {"0213": BYKY_PRINT_NAME, "0598": BYKY_PRINT_NAME}


def test_invoice_and_credit_note_print_the_station_s_receipt_text(settled, web):
    invoice = settled.invoice
    stored = invoice.company_name
    station_settings(invoice.branch, additional_header_1=ABU_DHABI, additional_header_2="Abu Dhabi & Al Ain",
                     header_1="Sharjah Corniche 1", header_2=PO_BOX,
                     footer_1="Company is not responsible for personal belongings", footer_2_arabic="شكرا لكم")

    for url in receipts(invoice) + issue_note(web, invoice):
        html = web.get(url).content.decode()
        assert f'bill-company">{ABU_DHABI}<' in html, url
        assert 'bill-company">ABU DHABI &amp; AL AIN<' in html, url
        assert "<span>SHARJAH CORNICHE 1</span>" in html, url
        assert f'bill-place-sub">{PO_BOX.upper()}<' in html, url                 # printed as typed
        assert "Company is not responsible for personal belongings" in html, url
        assert '<div dir="rtl" lang="ar">شكرا لكم</div>' in html, url

    invoice.refresh_from_db()
    assert invoice.company_name == stored                 # the stored invoice is untouched


def test_an_old_invoice_reprints_with_today_s_settings(settled, web):
    invoice = settled.invoice
    station_settings(invoice.branch, additional_header_1="OLD NAME LLC")
    assert "OLD NAME LLC" in web.get(receipts(invoice)[1]).content.decode()

    station_settings(invoice.branch, additional_header_1="NEW NAME LLC")
    html = web.get(receipts(invoice)[1]).content.decode()
    assert "NEW NAME LLC" in html and "OLD NAME LLC" not in html


def test_a_blank_company_line_takes_the_name_its_emirate_prints(settled, web, world):
    invoice = settled.invoice
    station_settings(invoice.branch, additional_header_1="")
    other = world["adc2"]
    other.location = invoice.branch.location
    other.save()
    station_settings(other, additional_header_1=ABU_DHABI)

    html = web.get(receipts(invoice)[1]).content.decode()
    assert f'bill-company">{ABU_DHABI}<' in html


def test_with_no_name_anywhere_it_falls_back_to_the_legal_name(settled, web):
    Company.objects.filter(pk=settled.company_id).update(short_code="0213")
    DeviceSettings.objects.filter(company=settled.company).update(additional_header_1="")

    html = web.get(receipts(settled.invoice)[1]).content.decode()
    assert f'bill-company">{BYKY_PRINT_NAME}<' in html


def test_a_station_without_settings_prints_its_name_and_emirate(settled, web):
    invoice = settled.invoice
    DeviceSettings.objects.filter(branch=invoice.branch).update(is_active=False)

    html = web.get(receipts(invoice)[1]).content.decode()
    assert f"<span>{invoice.branch.name.upper()}</span>" in html
    assert f'bill-place-sub">{invoice.branch.location.state.name.upper()}<' in html
    assert "bill-footnote" not in html                      # no footer text to print
