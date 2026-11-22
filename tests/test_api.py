from fastapi.testclient import TestClient

from app.main import app


def connecter(client, email):
    r = client.post("/auth/lien", json={"email": email})
    assert r.status_code == 200
    r = client.post("/auth/session", json={"token": r.json()["token_dev"]})
    assert r.status_code == 200
    return {"Authorization": "Bearer " + r.json()["session"]}


def test_parcours_complet_par_l_api(monde):
    c = TestClient(app)
    a = connecter(c, "a@x.org")  # administrateur + animateur, créé par le monde de test
    b = connecter(c, "b@x.org")
    cc = connecter(c, "c@x.org")
    d = connecter(c, "d@x.org")

    assert c.get("/moi").status_code == 401  # connexion requise
    eid = c.get("/moi", headers=a).json()["espaces"][0]["id"]

    r = c.post(f"/espaces/{eid}/propositions", headers=b, json={"titre": "Un titre", "texte": "Un texte"})
    pid = r.json()["id"]
    assert c.post(f"/propositions/{pid}/publication", headers=b, json={}).status_code == 200
    # Qualification par un animateur ; un simple membre est refusé avec la règle.
    r = c.put(f"/propositions/{pid}/qualification", headers=cc, json={"type_probleme": "valeurs"})
    assert r.status_code == 403 and "animateur" in r.json()["regle"]
    assert c.put(f"/propositions/{pid}/qualification", headers=a, json={"type_probleme": "valeurs"}).status_code == 200

    # Le lien de connexion ne sert qu'une fois.
    r = c.post("/auth/lien", json={"email": "b@x.org"})
    t = r.json()["token_dev"]
    assert c.post("/auth/session", json={"token": t}).status_code == 200
    assert c.post("/auth/session", json={"token": t}).status_code == 401

    for h in (cc, d):
        assert c.put(f"/propositions/{pid}/position", headers=h, json={"valeur": "accord"}).status_code == 200
    vue = c.get(f"/propositions/{pid}", headers=d).json()
    assert vue["statut"] == "dernier_appel"
    # Les positions sont secrètes : on ne voit que la répartition et la sienne.
    assert vue["repartition"]["accord"] == 3 and vue["ma_position"]["valeur"] == "accord"
    assert "positions" not in vue

    r = c.put(f"/propositions/{pid}/position", headers=d, json={"valeur": "peut-etre"})
    assert r.status_code == 422

    r = c.post(f"/propositions/{pid}/freins", headers=d, json={"type": "danger", "motif": "Danger réel"})
    assert r.status_code == 200
    assert c.get(f"/propositions/{pid}", headers=a).json()["suspendue"] is True

    accueil = c.get(f"/espaces/{eid}/accueil", headers=d).json()
    assert accueil["propositions"][0]["a_faire"] == "parole"  # celui qui a tiré le frein a la parole

    j = c.get(f"/espaces/{eid}/journal", headers=b).json()
    assert any(e["type"] == "frein_tire" and e["donnees"]["motif"] == "Danger réel" for e in j)
    assert c.get("/openapi.json").status_code == 200
    assert c.get("/").status_code == 200
