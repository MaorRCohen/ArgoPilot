import sqlite3
import uuid

import pytest
from sqlalchemy.exc import IntegrityError

import main

DEMO_FARM_ID = "b7e2c0a0-3c1d-4f0a-9a11-0c5d2e6f1001"  # seeded, has North block and East block
EAST_FARM_ID = "a9c1e4b2-6f70-4d8e-a144-3f8b5c904004"  # seeded, has West block and Greenhouse
NORTH_BLOCK_ID = "c8f3d1b0-4d2e-5a1b-8b22-1d6e3f702002"
EAST_BLOCK_ID = "d9a4e2c1-5e3f-4b6a-9c33-2e7f4a803003"
PLOT_FIELDS = {
    "id",
    "farm_id",
    "name",
    "area_m2",
    "crop_id",
    "planting_date",
    "soil_id",
    "row_spacing_m",
    "emitter_spacing_m",
    "emitter_id",
    "lat",
    "lon",
}


@pytest.fixture
def plot_payload():
    def make(**overrides):
        payload = {
            "name": "New block",
            "farm_id": DEMO_FARM_ID,
            "area_m2": 500,
            "crop_id": "tomato",
            "planting_date": "2026-05-01",
            "soil_id": "loam",
            "row_spacing_m": 1.5,
            "emitter_spacing_m": 0.4,
            "emitter_id": "dripnet-pc-1.0",
            "lat": 31.3,
            "lon": 34.8,
        }
        return {**payload, **overrides}

    return make


def create_plot(client, payload):
    return client.post("/v1/plots", json=payload)


def test_create_plot(client, plot_payload):
    response = create_plot(client, plot_payload())

    assert response.status_code == 201
    assert set(response.json()) == PLOT_FIELDS
    assert str(uuid.UUID(response.json()["id"])) == response.json()["id"]
    assert response.json()["name"] == "New block"


def test_list_plots(client):
    response = client.get("/v1/plots")

    assert response.status_code == 200
    assert len(response.json()) == 4
    assert all(set(plot) == PLOT_FIELDS for plot in response.json())


def test_list_plots_filtered_by_farm(client):
    response = client.get("/v1/plots", params={"farm_id": DEMO_FARM_ID})

    assert response.status_code == 200
    assert {plot["name"] for plot in response.json()} == {"North block", "East block"}
    assert all(plot["farm_id"] == DEMO_FARM_ID for plot in response.json())


def test_list_plots_for_unknown_farm(client, assert_problem):
    assert_problem(client.get("/v1/plots", params={"farm_id": "no-such-farm"}), 404, "NOT_FOUND")


def test_get_plot(client):
    response = client.get(f"/v1/plots/{NORTH_BLOCK_ID}")

    assert response.status_code == 200
    assert set(response.json()) == PLOT_FIELDS
    assert response.json()["name"] == "North block"


def test_get_unknown_plot(client, assert_problem):
    assert_problem(client.get("/v1/plots/no-such-plot"), 404, "NOT_FOUND")


def test_get_plot_area_north_block(client):
    response = client.get(f"/v1/plots/{NORTH_BLOCK_ID}/area")

    assert response.status_code == 200
    assert set(response.json()) == {"plot_id", "area_m2", "area_dunam"}
    assert response.json() == {"plot_id": NORTH_BLOCK_ID, "area_m2": 1000, "area_dunam": 1.0}


def test_get_plot_area_east_block(client):
    response = client.get(f"/v1/plots/{EAST_BLOCK_ID}/area")

    assert response.status_code == 200
    assert response.json() == {"plot_id": EAST_BLOCK_ID, "area_m2": 800, "area_dunam": 0.8}


def test_get_area_of_unknown_plot(client, assert_problem):
    response = client.get("/v1/plots/no-such-plot/area")

    assert_problem(response, 404, "NOT_FOUND")
    # Without this check, an unknown route would also pass: it returns the same 404 NOT_FOUND shape.
    assert response.json()["detail"] == "Plot not found"


def test_patch_one_field_keeps_others(client):
    before = client.get(f"/v1/plots/{NORTH_BLOCK_ID}").json()

    response = client.patch(f"/v1/plots/{NORTH_BLOCK_ID}", json={"area_m2": 1200})

    assert response.status_code == 200
    assert response.json() == {**before, "area_m2": 1200}
    assert client.get(f"/v1/plots/{NORTH_BLOCK_ID}").json() == response.json()


def test_patch_unknown_plot(client, assert_problem):
    assert_problem(client.patch("/v1/plots/no-such-plot", json={"area_m2": 1}), 404, "NOT_FOUND")


def test_patch_plot_with_empty_body(client, assert_problem):
    response = client.patch(f"/v1/plots/{NORTH_BLOCK_ID}", json={})

    assert_problem(response, 422, "VALIDATION")
    assert response.json()["detail"] == "no fields to update"


def test_patch_plot_with_null_value(client, assert_problem):
    response = client.patch(f"/v1/plots/{NORTH_BLOCK_ID}", json={"area_m2": None})

    assert_problem(response, 422, "VALIDATION")
    assert response.json()["detail"] == "area_m2: must not be null"


def test_patch_plot_to_another_farm(client):
    response = client.patch(f"/v1/plots/{NORTH_BLOCK_ID}", json={"farm_id": EAST_FARM_ID})

    assert response.status_code == 200
    assert response.json()["farm_id"] == EAST_FARM_ID


def test_patch_plot_to_unknown_farm(client, assert_problem):
    response = client.patch(f"/v1/plots/{NORTH_BLOCK_ID}", json={"farm_id": "no-such-farm"})

    assert_problem(response, 422, "VALIDATION")
    assert response.json()["detail"] == "farm_id: not found"


def test_patch_plot_to_farm_with_same_name(client, plot_payload, assert_problem):
    create_plot(client, plot_payload(name="North block", farm_id=EAST_FARM_ID))

    response = client.patch(f"/v1/plots/{NORTH_BLOCK_ID}", json={"farm_id": EAST_FARM_ID})

    assert_problem(response, 409, "CONFLICT")
    assert response.json()["detail"] == "plot name already exists in this farm"


def test_create_plot_with_duplicate_name_in_same_farm(client, plot_payload, assert_problem):
    response = create_plot(client, plot_payload(name="North block"))

    assert_problem(response, 409, "CONFLICT")
    assert response.json()["detail"] == "plot name already exists in this farm"


def test_create_plot_with_same_name_in_other_farm(client, plot_payload):
    response = create_plot(client, plot_payload(name="North block", farm_id=EAST_FARM_ID))

    assert response.status_code == 201
    assert (response.json()["name"], response.json()["farm_id"]) == ("North block", EAST_FARM_ID)


def test_create_plot_with_empty_name(client, plot_payload, assert_problem):
    assert_problem(create_plot(client, plot_payload(name="")), 422, "VALIDATION")


def test_create_plot_that_loses_unique_race_returns_409(
    client, plot_payload, assert_problem, monkeypatch
):
    # The name check is skipped, as if a second request had passed it at the same moment.
    # The real UNIQUE(farm_id, name) constraint then rejects the duplicate "North block".
    monkeypatch.setattr(main, "plot_name_taken", lambda *args, **kwargs: False)

    response = create_plot(client, plot_payload(name="North block"))

    assert_problem(response, 409, "CONFLICT")
    assert response.json()["detail"] == "plot name already exists in this farm"


def test_create_plot_that_loses_reference_race_returns_422(
    client, plot_payload, assert_problem, monkeypatch
):
    # The reference check is skipped, as if the crop were deleted just before the insert.
    # The real foreign key rejects the insert.
    monkeypatch.setattr(main, "check_references", lambda *args: None)

    response = create_plot(client, plot_payload(crop_id="no-such-crop"))

    assert_problem(response, 422, "VALIDATION")
    assert response.json()["detail"] == "referenced id: not found"


def test_create_plot_with_other_integrity_error_returns_500(
    client_no_reraise, plot_payload, assert_problem, monkeypatch
):
    # Only UNIQUE(farm_id, name) maps to 409 and a foreign key to 422; any other IntegrityError is a bug.
    monkeypatch.setattr(main, "plot_name_taken", lambda *args, **kwargs: False)

    def insert_breaks_not_null(*args):
        raise IntegrityError(
            "INSERT INTO plots", {}, sqlite3.IntegrityError("NOT NULL constraint failed: plots.name")
        )

    monkeypatch.setattr(main, "insert_plot", insert_breaks_not_null)

    response = create_plot(client_no_reraise, plot_payload())

    assert_problem(response, 500, "UNAVAILABLE")
    assert response.json()["detail"] == "Internal server error"
    assert "NOT NULL" not in response.text


@pytest.mark.parametrize("field", ["farm_id", "crop_id", "soil_id", "emitter_id"])
def test_create_plot_with_unknown_reference(client, plot_payload, assert_problem, field):
    response = create_plot(client, plot_payload(**{field: "no-such-id"}))

    assert_problem(response, 422, "VALIDATION")
    assert response.json()["detail"] == f"{field}: not found"


@pytest.mark.parametrize(
    "overrides",
    [
        {"area_m2": 0},
        {"row_spacing_m": 0},
        {"emitter_spacing_m": 0},
        {"lat": 91},
        {"lon": 181},
        {"planting_date": "2026-13-45"},
        {"nmae": "typo"},
    ],
)
def test_create_plot_with_invalid_value(client, plot_payload, assert_problem, overrides):
    assert_problem(create_plot(client, plot_payload(**overrides)), 422, "VALIDATION")


def test_delete_plot(client, assert_problem):
    assert client.delete(f"/v1/plots/{NORTH_BLOCK_ID}").status_code == 204
    assert_problem(client.get(f"/v1/plots/{NORTH_BLOCK_ID}"), 404, "NOT_FOUND")


def test_delete_plot_twice(client, assert_problem):
    client.delete(f"/v1/plots/{NORTH_BLOCK_ID}")

    assert_problem(client.delete(f"/v1/plots/{NORTH_BLOCK_ID}"), 404, "NOT_FOUND")


# Time zones: the clock is frozen at 2026-11-03 22:00 UTC (see conftest.py).
def test_planting_date_accepted_where_it_is_already_tomorrow(client, plot_payload):
    # Tokyo is already Nov 4 at this moment.
    response = create_plot(
        client, plot_payload(lat=35.68, lon=139.69, planting_date="2026-11-04")
    )

    assert response.status_code == 201
    assert response.json()["planting_date"] == "2026-11-04"


def test_planting_date_rejected_where_it_is_still_today(client, plot_payload, assert_problem):
    # London is still Nov 3 at this moment.
    response = create_plot(
        client, plot_payload(lat=51.5, lon=-0.12, planting_date="2026-11-04")
    )

    assert_problem(response, 422, "VALIDATION")
    assert response.json()["detail"] == "planting_date is in the future"


# Postgres-proof tests (run on SQLite and Postgres).
def test_patch_plot_without_planting_date_returns_200(client):
    # The stored date is read back as a date object on Postgres; it must still be re-checked and returned as text.
    response = client.patch(f"/v1/plots/{NORTH_BLOCK_ID}", json={"name": "Renamed block"})

    assert response.status_code == 200
    assert response.json()["name"] == "Renamed block"
    assert isinstance(response.json()["planting_date"], str)


def test_plot_with_unknown_crop_soil_emitter_farm_is_422(client, plot_payload, assert_problem):
    for field in ("crop_id", "soil_id", "emitter_id", "farm_id"):
        response = create_plot(client, plot_payload(**{field: "no-such-id"}))
        assert_problem(response, 422, "VALIDATION")


def test_duplicate_plot_name_is_409(client, plot_payload, assert_problem):
    assert create_plot(client, plot_payload(name="Twin")).status_code == 201

    assert_problem(create_plot(client, plot_payload(name="Twin")), 409, "CONFLICT")


def test_plot_response_has_iso_date_and_float_lat_lon(client):
    plot = client.get(f"/v1/plots/{NORTH_BLOCK_ID}").json()

    assert isinstance(plot["planting_date"], str)
    assert len(plot["planting_date"]) == 10 and plot["planting_date"][4] == "-"
    for field in ("lat", "lon", "area_m2", "row_spacing_m", "emitter_spacing_m"):
        assert isinstance(plot[field], (int, float)), field
    assert isinstance(plot["lat"], float) and isinstance(plot["lon"], float)


# PUT /v1/plots/{plot_id}/emitter: the agent's change_emitter tool.
EMITTER_PATH = f"/v1/plots/{NORTH_BLOCK_ID}/emitter"


def test_change_emitter_changes_only_the_emitter(client):
    before = client.get(f"/v1/plots/{NORTH_BLOCK_ID}").json()

    response = client.put(EMITTER_PATH, json={"emitter_id": "dripnet-pc-2.0"})

    assert response.status_code == 200
    assert response.json() == {**before, "emitter_id": "dripnet-pc-2.0"}
    assert client.get(f"/v1/plots/{NORTH_BLOCK_ID}").json() == response.json()


def test_change_emitter_twice_gives_the_same_result(client):
    first = client.put(EMITTER_PATH, json={"emitter_id": "dripnet-pc-2.0"})
    second = client.put(EMITTER_PATH, json={"emitter_id": "dripnet-pc-2.0"})

    assert second.status_code == 200
    assert second.json() == first.json()


def test_change_emitter_to_unknown_emitter(client, assert_problem):
    before = client.get(f"/v1/plots/{NORTH_BLOCK_ID}").json()

    assert_problem(client.put(EMITTER_PATH, json={"emitter_id": "no-such-emitter"}), 422, "VALIDATION")
    assert client.get(f"/v1/plots/{NORTH_BLOCK_ID}").json() == before


def test_change_emitter_of_unknown_plot(client, assert_problem):
    response = client.put("/v1/plots/no-such-plot/emitter", json={"emitter_id": "dripnet-pc-2.0"})

    assert_problem(response, 404, "NOT_FOUND")
    # A missing route is also a 404 NOT_FOUND, with the detail "Not Found": the exact text proves the endpoint ran.
    assert response.json()["detail"] == "Plot not found"


def test_change_emitter_with_extra_field_changes_nothing(client, assert_problem):
    before = client.get(f"/v1/plots/{NORTH_BLOCK_ID}").json()

    response = client.put(EMITTER_PATH, json={"emitter_id": "dripnet-pc-2.0", "area_m2": 1})

    assert_problem(response, 422, "VALIDATION")
    assert client.get(f"/v1/plots/{NORTH_BLOCK_ID}").json() == before


def test_change_emitter_with_empty_body(client, assert_problem):
    assert_problem(client.put(EMITTER_PATH, json={}), 422, "VALIDATION")
