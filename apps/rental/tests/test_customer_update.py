"""POST /api/v1/operator/customers/update-name (owner, 10 Dec 2026 for the name,
15 Dec 2026 for every field but the phone): any signed-in operator edits a
customer by customer_id. Only the fields sent change; "" clears one. Only the
customer record changes; orders and invoices keep their saved name. Every real
change is logged once per update (CustomerChange), shown on no screen."""

import datetime

from apps.rental.models import Customer, CustomerChange
from apps.rental.tests.conftest import make_customer
from apps.rental.tests.test_api import call, fresh_throttle, token, world  # noqa: F401 (fixtures)

URL = "/api/v1/operator/customers/update-name"


def update(client, token, **request_data):  # noqa: F811
    return call(client, URL, request_data, token=token)


def test_a_customer_is_renamed_and_the_change_logged(client, world, token):  # noqa: F811
    customer = make_customer(world, first_name="Ahmed", last_name="Ali")

    body = update(client, token, customer_id=customer.pk, first_name="  Ahmad ", last_name="Al Ali").json()

    assert body["code"] == "ok", body
    data = body["data"]
    assert (data["first_name"], data["last_name"], data["changed"]) == ("Ahmad", "Al Ali", True)
    assert data["changed_fields"] == ["first_name", "last_name"]
    customer.refresh_from_db()
    assert (customer.first_name, customer.last_name) == ("Ahmad", "Al Ali")
    log = CustomerChange.objects.get()
    assert log.changes == {"first_name": {"old": "Ahmed", "new": "Ahmad"},
                           "last_name": {"old": "Ali", "new": "Al Ali"}}
    assert log.created_by.username and log.branch == world["adc1"] and log.device_id is not None


def test_every_detail_but_the_phone_can_change(client, world, token):  # noqa: F811
    customer = make_customer(world, first_name="Ahmed", id_no="784-1", nationality="UAE")

    body = update(client, token, customer_id=customer.pk, gender="male", date_of_birth="1990-05-01",
                  nationality="India", id_type="passport", id_no=" P123 ", email="a@b.ae",
                  address="Dubai", remarks="VIP", mobile_no="509999999").json()

    assert body["code"] == "ok", body
    customer.refresh_from_db()
    assert (customer.gender, customer.date_of_birth, customer.nationality, customer.id_type, customer.id_no,
            customer.email, customer.address, customer.remarks) == (
        "male", datetime.date(1990, 5, 1), "India", "passport", "P123", "a@b.ae", "Dubai", "VIP")
    assert customer.mobile_no == "501234567"            # the phone is not editable; extra keys are ignored
    assert body["data"]["changed_fields"] == ["gender", "date_of_birth", "nationality", "id_type", "id_no",
                                              "email", "address", "remarks"]
    assert CustomerChange.objects.get().changes["id_no"] == {"old": "784-1", "new": "P123"}


def test_only_the_fields_sent_change_and_blank_clears(client, world, token):  # noqa: F811
    customer = make_customer(world, first_name="Ahmed", last_name="Ali", id_no="784-1",
                             date_of_birth=datetime.date(1990, 5, 1))

    body = update(client, token, customer_id=customer.pk, id_no="", date_of_birth=None).json()

    assert body["code"] == "ok" and body["data"]["changed_fields"] == ["date_of_birth", "id_no"]
    customer.refresh_from_db()
    assert (customer.first_name, customer.last_name, customer.id_no, customer.date_of_birth) == (
        "Ahmed", "Ali", "", None)
    assert CustomerChange.objects.get().changes["date_of_birth"] == {"old": "1990-05-01", "new": ""}


def test_the_same_values_again_change_and_log_nothing(client, world, token):  # noqa: F811
    customer = make_customer(world, first_name="Ahmed", last_name="", id_no="784-1")

    body = update(client, token, customer_id=customer.pk, first_name="Ahmed", id_no="784-1").json()
    nothing = update(client, token, customer_id=customer.pk).json()

    assert body["code"] == "ok" and body["data"]["changed"] is False and body["data"]["changed_fields"] == []
    assert nothing["code"] == "ok" and nothing["data"]["changed"] is False
    assert not CustomerChange.objects.exists()


def test_each_update_is_one_new_log_row(client, world, token):  # noqa: F811
    customer = make_customer(world, first_name="A")
    update(client, token, customer_id=customer.pk, first_name="B")
    update(client, token, customer_id=customer.pk, first_name="C", last_name="D")

    rows = [row.changes for row in CustomerChange.objects.order_by("at", "id")]
    assert rows == [{"first_name": {"old": "A", "new": "B"}},
                    {"first_name": {"old": "B", "new": "C"}, "last_name": {"old": "", "new": "D"}}]


def test_rules_match_create(client, world, token):  # noqa: F811
    customer = make_customer(world)

    empty = update(client, token, customer_id=customer.pk, first_name="")
    too_long = update(client, token, customer_id=customer.pk, first_name="x" * 101)
    bad = update(client, token, customer_id=customer.pk, gender="X", email="nope", date_of_birth="01-05-1990")

    assert empty.status_code == 400 and "first_name" in empty.json()["data"]["errors"]
    assert too_long.status_code == 400 and "first_name" in too_long.json()["data"]["errors"]
    assert bad.status_code == 400 and {"gender", "email", "date_of_birth"} <= set(bad.json()["data"]["errors"])
    assert Customer.objects.get().first_name == "Ahmed" and not CustomerChange.objects.exists()


def test_an_unknown_or_other_company_customer_is_404(client, world, token):  # noqa: F811
    theirs = make_customer(world, company=world["other"], customer_code="CU009", mobile_no="509999999")

    assert update(client, token, customer_id=999999, first_name="X").status_code == 404
    assert update(client, token, customer_id=theirs.pk, first_name="X").status_code == 404
    theirs.refresh_from_db()
    assert theirs.first_name == "Ahmed"


def test_needs_a_signed_in_operator(client, world):  # noqa: F811
    assert update(client, None, customer_id=1, first_name="X").status_code == 401
