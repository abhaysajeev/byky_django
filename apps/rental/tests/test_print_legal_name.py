"""Web printouts show BYKY's legal name (owner, 4 Dec 2026), hardcoded by
company short code. Only the printouts change: screens and the stored
invoice keep the company's own name, and other companies print their own."""

import pytest

from apps.company.models import Company
from apps.rental.models import CreditNote
from apps.rental.tests import test_credit_notes as notes
from apps.rental.views import BYKY_PRINT_NAME, PRINT_LEGAL_NAME

pytestmark = pytest.mark.django_db

call, booking = notes.call, notes.booking
world, token, fresh_throttle, shop = notes.world, notes.token, notes.fresh_throttle, notes.shop
booked, returned, settled, web = notes.booked, notes.returned, notes.settled, notes.web

LEGAL = BYKY_PRINT_NAME.upper()


def as_byky(company):
    Company.objects.filter(pk=company.pk).update(short_code="0213")


def test_both_known_byky_codes_map_to_the_legal_name():
    assert PRINT_LEGAL_NAME == {"0213": BYKY_PRINT_NAME, "0598": BYKY_PRINT_NAME}
    assert BYKY_PRINT_NAME == "BYKY SPORTS LEISURE EQUIP.RENTAL L.L.C - S.P"


def test_the_invoice_printouts_show_the_legal_name_for_byky(settled, web):
    as_byky(settled.company)
    invoice = settled.invoice
    stored = invoice.company_name

    for url in (f"/rental/invoice/{invoice.pk}/receipt/", f"/rental/invoice/{invoice.pk}/print/"):
        html = web.get(url).content.decode()
        assert LEGAL in html, url
        assert f"bill-company\">{LEGAL}<" in html, url

    invoice.refresh_from_db()
    assert invoice.company_name == stored                 # the stored invoice is untouched


def test_another_company_prints_its_own_name(settled, web):
    Company.objects.filter(pk=settled.company_id).update(short_code="9999")
    invoice = settled.invoice
    html = web.get(f"/rental/invoice/{invoice.pk}/print/").content.decode()
    assert f"bill-company\">{invoice.company_name.upper()}<" in html and LEGAL not in html


def test_the_credit_note_printouts_show_the_legal_name_for_byky(client, token, settled, web):
    as_byky(settled.company)
    notes.post(web, f"/rental/credit-note/issue/{settled.invoice.pk}/", {"net_amount": "21.00"})
    note = CreditNote.objects.get()

    for url in (f"/rental/credit-note/{note.pk}/receipt/", f"/rental/credit-note/{note.pk}/print/"):
        html = web.get(url).content.decode()
        assert LEGAL in html and "TAX CREDIT NOTE" in html, url


def test_another_companys_credit_note_prints_its_own_name(client, token, settled, web):
    Company.objects.filter(pk=settled.company_id).update(short_code="9999")
    notes.post(web, f"/rental/credit-note/issue/{settled.invoice.pk}/", {"net_amount": "21.00"})
    note = CreditNote.objects.get()

    html = web.get(f"/rental/credit-note/{note.pk}/print/").content.decode()
    assert f"bill-company\">{settled.invoice.company_name.upper()}<" in html and LEGAL not in html
