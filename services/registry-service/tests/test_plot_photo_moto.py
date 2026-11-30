"""Plot photos on moto's in-memory S3: real round-trips through the real get_s3() (no override).

The Stubber tests in test_plot_photo.py check exact S3 parameters and S3 errors. moto keeps the objects, so these
tests check what a client gets back. No wrong-owner test: moto 5.2.6 accepts any ExpectedBucketOwner (checked for
put, get and head), so such a test would pass without proving anything.
"""

import pytest
from sqlalchemy import text

import db

NORTH_BLOCK_ID = "c8f3d1b0-4d2e-5a1b-8b22-1d6e3f702002"  # seeded plot "North block"
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic png"
JPEG = b"\xff\xd8\xff\xe0" + b"synthetic jpeg"
WEBP = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"synthetic webp"


def upload(client, data, content_type):
    return client.post(f"/v1/plots/{NORTH_BLOCK_ID}/photo", files={"file": ("photo", data, content_type)})


def download(client):
    return client.get(f"/v1/plots/{NORTH_BLOCK_ID}/photo")


def photo_rows():
    with db.engine.connect() as conn:
        result = conn.execute(text("SELECT key FROM plot_photos WHERE plot_id = :id"), {"id": NORTH_BLOCK_ID})
        return [tuple(row) for row in result]


@pytest.mark.parametrize(
    ("data", "content_type"),
    [(PNG, "image/png"), (JPEG, "image/jpeg"), (WEBP, "image/webp")],
    ids=["png", "jpeg", "webp"],
)
def test_upload_then_download_returns_the_same_bytes_and_type(client, moto_s3, data, content_type):
    assert upload(client, data, content_type).status_code == 201

    response = download(client)

    assert response.status_code == 200
    assert response.content == data
    assert response.headers["content-type"] == content_type
    assert response.headers["x-content-type-options"] == "nosniff"


def test_replaced_photo_downloads_the_new_bytes(client, moto_s3):
    assert upload(client, PNG, "image/png").status_code == 201
    assert upload(client, JPEG, "image/jpeg").status_code == 201

    response = download(client)

    assert response.content == JPEG
    assert response.headers["content-type"] == "image/jpeg"


def test_deleted_plot_leaves_no_photo_row_and_no_download(client, moto_s3, assert_problem):
    assert upload(client, PNG, "image/png").status_code == 201
    assert client.delete(f"/v1/plots/{NORTH_BLOCK_ID}").status_code == 204

    response = download(client)

    assert_problem(response, 404, "NOT_FOUND")
    assert photo_rows() == []
