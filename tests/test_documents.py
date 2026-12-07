"""Documents and photos: storing once, linking, photos shrunk, merge, and the endpoints."""
import io

import pytest
from PIL import Image

from stjparts import services


def make_part(conn, name, brand=""):
    return services.create_part(conn, {"name": name, "brand": brand}, "BA")["id"]


def jpeg(width, height):
    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 80, 20)).save(out, "JPEG")
    return out.getvalue()


def test_same_file_is_stored_once_and_linked(conn):
    a, b = make_part(conn, "Valve 5/2", "Festo"), make_part(conn, "Valve 5/3", "Festo")
    pdf = b"%PDF-1.4 fake manual"
    first = services.add_document(conn, a, pdf, "festo_instr_final.pdf", "application/pdf", "VUVG instructions", "Manual", "ba")
    assert first["existing"] is False and first["document"]["title"] == "VUVG instructions"
    assert first["document"]["created_by"] == "BA"
    again = services.add_document(conn, b, pdf, "festo_instr_final(2).pdf", "application/pdf", "", "Manual", "BA")
    assert again["existing"] is True and again["document"]["id"] == first["document"]["id"]
    assert [p["name"] for p in again["document"]["parts"]] == ["Valve 5/2", "Valve 5/3"]
    assert len(list(services.files_dir(conn).rglob("*.pdf"))) == 1
    assert services.get_part(conn, b)["documents"][0]["part_count"] == 2


def test_photo_is_shrunk_and_title_defaults_to_file_name(conn):
    a = make_part(conn, "Pump")
    doc = services.add_document(conn, a, jpeg(4000, 3000), "IMG_2041.JPG", "image/jpeg", "", "Photo", "BA")["document"]
    assert doc["kind"] == "Photo" and doc["mime"] == "image/jpeg" and doc["title"] == "IMG 2041"
    path, _ = services.document_file(conn, doc["id"])
    assert max(Image.open(path).size) == services.PHOTO_LONG_SIDE


def test_picture_left_as_other_becomes_a_photo_but_a_drawing_stays_full_size(conn):
    a = make_part(conn, "Gearbox")
    pic = services.add_document(conn, a, jpeg(2000, 1000), "nameplate.png", "image/png", "", "Other", "BA")["document"]
    assert pic["kind"] == "Photo" and pic["filename"] == "nameplate.jpg"
    drawing = services.add_document(conn, a, jpeg(2400, 1200), "GA.jpg", "image/jpeg", "", "Drawing", "BA")["document"]
    assert drawing["kind"] == "Drawing" and Image.open(services.document_file(conn, drawing["id"])[0]).size == (2400, 1200)
    assert [d["kind"] for d in services.get_part(conn, a)["documents"]] == ["Photo", "Drawing"]


def test_bad_uploads_are_refused(conn):
    a = make_part(conn, "Seal")
    with pytest.raises(services.ServiceError, match="empty"):
        services.add_document(conn, a, b"", "x.pdf")
    with pytest.raises(services.ServiceError, match="kind"):
        services.add_document(conn, a, b"data", "x.pdf", kind="Recipe")
    with pytest.raises(services.NotFound):
        services.add_document(conn, 999, b"data", "x.pdf")


def test_library_search_suggests_same_brand_and_skips_own(conn):
    a, b, c = make_part(conn, "Valve 5/2", "Festo"), make_part(conn, "Valve 5/3", "Festo"), make_part(conn, "Motor", "WEG")
    services.add_document(conn, c, b"weg", "weg.pdf", title="WEG motor manual", kind="Manual")
    services.add_document(conn, a, b"festo", "f.pdf", title="VUVG instructions", kind="Manual")
    titles = [d["title"] for d in services.list_documents(conn, "", b)]
    assert titles == ["VUVG instructions", "WEG motor manual"]
    assert [d["title"] for d in services.list_documents(conn, "", a)] == ["WEG motor manual"]
    assert [d["title"] for d in services.list_documents(conn, "valve 5/2", c)] == ["VUVG instructions"]


def test_link_unlink_and_merge_keep_documents(conn):
    a, b = make_part(conn, "Bearing 6204"), make_part(conn, "Bearing, ball, 6204-2RS")
    doc = services.add_document(conn, b, b"sheet", "6204.pdf", kind="Datasheet")["document"]
    services.link_documents(conn, a, [doc["id"], doc["id"]])
    assert len(services.part_documents(conn, a)) == 1
    services.unlink_document(conn, a, doc["id"])
    assert services.part_documents(conn, a) == [] and services.get_document(conn, doc["id"])
    services.merge_parts(conn, a, b, "BA")
    assert [d["title"] for d in services.get_part(conn, a)["documents"]] == ["6204"]


def test_document_endpoints(client):
    pid = client.post("/api/parts", json={"name": "Valve", "brand": "Festo", "who": "BA"}).json()["id"]
    r = client.post(f"/api/parts/{pid}/documents", files={"file": ("manual.pdf", b"%PDF-1.4 x", "application/pdf")},
                    data={"kind": "Quote", "title": "Festo quote Q-55812", "price": "$412", "valid_until": "2027-01-31", "who": "ba"})
    assert r.status_code == 200, r.text
    doc = r.json()["document"]
    assert doc["price"] == "$412" and doc["valid_until"] == "2027-01-31"
    f = client.get(f"/api/documents/{doc['id']}/file")
    assert f.status_code == 200 and f.content == b"%PDF-1.4 x" and f.headers["content-disposition"].startswith("inline")
    assert client.get(f"/api/documents/{doc['id']}/file?download=true").headers["content-disposition"].startswith("attachment")
    other = client.post("/api/parts", json={"name": "Valve 2", "who": "BA"}).json()["id"]
    assert client.get(f"/api/documents?part_id={other}").json()[0]["title"] == "Festo quote Q-55812"
    assert len(client.post(f"/api/parts/{other}/documents/link", json={"document_ids": [doc["id"]]}).json()) == 1
    assert client.delete(f"/api/parts/{other}/documents/{doc['id']}").json() == []
    assert client.get(f"/api/parts/{pid}").json()["documents"][0]["kind"] == "Quote"
    r = client.post(f"/api/parts/{pid}/documents", files={"file": ("x.pdf", b"", "application/pdf")}, data={"kind": "Manual"})
    assert r.status_code == 400 and "empty" in r.json()["error"]
