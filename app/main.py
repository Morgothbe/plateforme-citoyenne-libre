"""API publique de la Plateforme Citoyenne Libre (v1, pilote).

Le site web n'utilise que cette API ; toutes les règles sont appliquées par le serveur
(voir service.py). Documentation OpenAPI : /docs et /openapi.json.
"""
import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db as database
from . import service as s

STATIC = Path(__file__).parent / "static"
DEV = os.environ.get("PCL_DEV") == "1"


@asynccontextmanager
async def lifespan(app):
    database.init()

    async def boucle():
        while True:
            await asyncio.sleep(60)
            try:
                conn = database.connect()
                s.tick(conn)
                conn.commit()
                s.envoyer_courriels(conn)
                conn.commit()
                conn.close()
            except Exception as e:  # le moteur de délais ne doit jamais s'arrêter
                print("tick:", e)

    tache = asyncio.create_task(boucle())
    yield
    tache.cancel()


app = FastAPI(title="Plateforme Citoyenne Libre", version="1.0.0", lifespan=lifespan,
              description="Délibération citoyenne : positionnement, parole à la minorité, carte des arguments, frein d'urgence. "
                          "Chaque refus renvoie la règle qui l'explique dans le champ `regle`.")


@app.exception_handler(s.RegleError)
async def regle_handler(request: Request, exc: s.RegleError):
    return JSONResponse(status_code=exc.http, content={"regle": exc.regle})


def get_db():
    conn = database.connect()
    try:
        yield conn
        conn.commit()
        try:
            s.envoyer_courriels(conn)
            conn.commit()
        except Exception as e:  # un SMTP en panne ne doit pas faire échouer l'action
            print("courriels:", e)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def moi(authorization: Optional[str] = Header(None), db=Depends(get_db)):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise s.RegleError("Connexion requise.", 401)
    return s.membre_de_session(db, authorization[7:].strip())


# ----------------------------------------------------------------- modèles

class Email(BaseModel):
    email: str

class Jeton(BaseModel):
    token: str

class Nom(BaseModel):
    nom: str

class NouvelEspace(BaseModel):
    nom: str
    charte: str = ""

class Invitation(BaseModel):
    email: str
    roles: list[str] = []

class Roles(BaseModel):
    roles: list[str] = []

class Parametres(BaseModel):
    nom: Optional[str] = None
    charte: Optional[str] = None
    duree_tour_h: Optional[float] = None
    quorum_pct: Optional[float] = None
    dernier_appel_h: Optional[float] = None
    soutiens_ressenti: Optional[int] = None
    description: Optional[str] = None
    themes: Optional[str] = Field(None, description="thèmes séparés par des virgules")
    ouvert_aux_liens: Optional[bool] = Field(None, description="apparaître dans l'annuaire et accepter les demandes de lien")

class NouvelleProposition(BaseModel):
    titre: str
    texte: str

class Publication(BaseModel):
    type_probleme: Optional[str] = None

class Qualification(BaseModel):
    type_probleme: str

class Texte(BaseModel):
    texte: str

class Position(BaseModel):
    valeur: str = Field(description="accord, desaccord ou indecis")

class Ralliement(BaseModel):
    actif: bool = True

class Contestation(BaseModel):
    contestee: bool = True

class NouveauFrein(BaseModel):
    type: str = Field(description="danger, argument ou ressenti")
    motif: str = ""
    argument: Optional[str] = None

class Regroupement(BaseModel):
    dans: int

class Motif(BaseModel):
    motif: str

class NouvelleClarification(BaseModel):
    membre_id: int

class Note(BaseModel):
    type: str = Field(description="note, reformulation (animateur) ou reponse (personne concernée)")
    texte: str

class Suite(BaseModel):
    suite: str

class DemandeLiaison(BaseModel):
    cible_id: int
    message: str = ""

class ReponseLiaison(BaseModel):
    accepter: bool


def maintenant():
    return s.maintenant()


# ----------------------------------------------------------------- identité

@app.post("/auth/lien", tags=["identité"], summary="Demander un lien de connexion par e-mail")
def auth_lien(b: Email, db=Depends(get_db)):
    token = s.demander_lien(db, b.email, maintenant())
    # En développement seulement : le lien est renvoyé directement (aucun serveur d'e-mail nécessaire).
    return {"ok": True, **({"lien_dev": s.lien_site(f"#/connexion/{token}"), "token_dev": token} if DEV else {})}


@app.post("/auth/session", tags=["identité"], summary="Échanger le lien reçu contre une session")
def auth_session(b: Jeton, db=Depends(get_db)):
    session, m = s.ouvrir_session(db, b.token, maintenant())
    return {"session": session, "membre": {"id": m["id"], "nom": m["nom"], "email": m["email"]}}


@app.get("/moi", tags=["identité"])
def get_moi(m=Depends(moi), db=Depends(get_db)):
    espaces = [{"id": r["id"], "nom": r["nom"], "roles": r["role"].split(",")} for r in
               db.execute("SELECT e.id, e.nom, a.role FROM adhesions a JOIN espaces e ON e.id=a.espace_id WHERE a.membre_id=? ORDER BY e.id", (m["id"],))]
    return {"id": m["id"], "nom": m["nom"], "email": m["email"], "espaces": espaces}


@app.put("/moi", tags=["identité"], summary="Changer son nom affiché")
def put_moi(b: Nom, m=Depends(moi), db=Depends(get_db)):
    s.renommer(db, m["id"], b.nom)
    return {"ok": True}


@app.get("/moi/export", tags=["identité"], summary="Exporter ses données")
def export(m=Depends(moi), db=Depends(get_db)):
    return s.exporter_donnees(db, m["id"])


@app.delete("/moi", tags=["identité"], summary="Effacer son compte (messages anonymisés, journal conservé)")
def delete_moi(m=Depends(moi), db=Depends(get_db)):
    s.supprimer_compte(db, m["id"], maintenant())
    return {"ok": True}


# ----------------------------------------------------------------- espaces

@app.post("/espaces", tags=["espaces"], summary="Créer un espace (le créateur en est l'administrateur)")
def creer_espace(b: NouvelEspace, m=Depends(moi), db=Depends(get_db)):
    return {"id": s.creer_espace(db, m["id"], b.nom, b.charte, maintenant())}


@app.get("/espaces/{eid}/accueil", tags=["espaces"], summary="Accueil : propositions en cours, celles qui attendent la personne en tête")
def accueil(eid: int, m=Depends(moi), db=Depends(get_db)):
    return s.accueil(db, m["id"], eid)


@app.get("/espaces/{eid}/journal", tags=["espaces"], summary="Journal des événements (positions secrètes)")
def journal(eid: int, proposition_id: Optional[int] = None, m=Depends(moi), db=Depends(get_db)):
    return s.journal(db, m["id"], eid, proposition_id)


@app.get("/espaces/{eid}/animation", tags=["animation"])
def animation(eid: int, m=Depends(moi), db=Depends(get_db)):
    return s.animation(db, m["id"], eid)


@app.get("/espaces/{eid}/administration", tags=["administration"])
def administration(eid: int, m=Depends(moi), db=Depends(get_db)):
    return s.administration(db, m["id"], eid)


@app.post("/espaces/{eid}/membres", tags=["administration"], summary="Inviter un membre")
def inviter(eid: int, b: Invitation, m=Depends(moi), db=Depends(get_db)):
    return {"id": s.inviter(db, m["id"], eid, b.email, b.roles, maintenant())}


@app.put("/espaces/{eid}/membres/{mid}/roles", tags=["administration"], summary="Désigner animateurs et administrateurs")
def roles(eid: int, mid: int, b: Roles, m=Depends(moi), db=Depends(get_db)):
    s.changer_roles(db, m["id"], eid, mid, b.roles, maintenant())
    return {"ok": True}


@app.delete("/espaces/{eid}/membres/{mid}", tags=["administration"], summary="Retirer un membre")
def retirer(eid: int, mid: int, m=Depends(moi), db=Depends(get_db)):
    s.retirer_membre(db, m["id"], eid, mid, maintenant())
    return {"ok": True}


@app.put("/espaces/{eid}/parametres", tags=["administration"], summary="Régler durée des tours, quorum, dernier appel, soutiens")
def parametres(eid: int, b: Parametres, m=Depends(moi), db=Depends(get_db)):
    s.regler_parametres(db, m["id"], eid, b.model_dump(), maintenant())
    return {"ok": True}


# ----------------------------------------------------------------- propositions

@app.post("/espaces/{eid}/propositions", tags=["propositions"], summary="Créer une proposition en brouillon")
def creer_proposition(eid: int, b: NouvelleProposition, m=Depends(moi), db=Depends(get_db)):
    return {"id": s.creer_proposition(db, m["id"], eid, b.titre, b.texte, maintenant())}


@app.post("/propositions/{pid}/publication", tags=["propositions"], summary="Publier et ouvrir la délibération")
def publication(pid: int, b: Publication, m=Depends(moi), db=Depends(get_db)):
    s.publier(db, m["id"], pid, b.type_probleme, maintenant())
    return {"ok": True}


@app.put("/propositions/{pid}/qualification", tags=["animation"], summary="Qualifier le problème à l'ouverture (animateur)")
def qualification(pid: int, b: Qualification, m=Depends(moi), db=Depends(get_db)):
    s.qualifier(db, m["id"], pid, b.type_probleme, maintenant())
    return {"ok": True}


@app.post("/propositions/{pid}/versions", tags=["propositions"], summary="Publier une nouvelle version (auteur)")
def versions(pid: int, b: Texte, m=Depends(moi), db=Depends(get_db)):
    return {"numero": s.nouvelle_version(db, m["id"], pid, b.texte, maintenant())}


@app.post("/propositions/{pid}/retrait", tags=["propositions"], summary="Retirer sa proposition (auteur)")
def retrait(pid: int, m=Depends(moi), db=Depends(get_db)):
    s.retirer_proposition(db, m["id"], pid, maintenant())
    return {"ok": True}


@app.get("/propositions/{pid}", tags=["propositions"], summary="État : statut, version, tour, répartition, ma position")
def proposition(pid: int, m=Depends(moi), db=Depends(get_db)):
    return s.vue_proposition(db, m["id"], pid)


@app.put("/propositions/{pid}/position", tags=["positions"], summary="Prendre ou changer sa position")
def position(pid: int, b: Position, m=Depends(moi), db=Depends(get_db)):
    s.prendre_position(db, m["id"], pid, b.valeur, maintenant())
    return {"ok": True}


@app.get("/propositions/{pid}/evolution", tags=["positions"], summary="Évolution de la répartition dans le temps")
def evolution(pid: int, m=Depends(moi), db=Depends(get_db)):
    return s.evolution(db, m["id"], pid)


@app.post("/propositions/{pid}/tour/fin-de-parole", tags=["tours"], summary="Indiquer « J'ai dit l'essentiel »")
def fin_de_parole(pid: int, m=Depends(moi), db=Depends(get_db)):
    s.fin_de_parole(db, m["id"], pid, maintenant())
    return {"ok": True}


# ----------------------------------------------------------------- arguments

@app.get("/propositions/{pid}/arguments", tags=["arguments"], summary="Carte des arguments")
def carte(pid: int, m=Depends(moi), db=Depends(get_db)):
    return s.carte_arguments(db, m["id"], pid)


@app.post("/propositions/{pid}/arguments", tags=["arguments"], summary="Publier un argument")
def publier_argument(pid: int, b: Texte, m=Depends(moi), db=Depends(get_db)):
    return {"id": s.publier_argument(db, m["id"], pid, b.texte, maintenant())}


@app.post("/arguments/{aid}/reponses", tags=["arguments"], summary="Répondre à un argument")
def repondre(aid: int, b: Texte, m=Depends(moi), db=Depends(get_db)):
    return {"id": s.repondre(db, m["id"], aid, b.texte, maintenant())}


@app.put("/arguments/{aid}", tags=["responsabilité des propos"], summary="Modifier son argument (auteur seul ; l'ancien texte reste dans l'historique)")
def modifier_argument(aid: int, b: Texte, m=Depends(moi), db=Depends(get_db)):
    s.modifier_argument(db, m["id"], aid, b.texte, maintenant())
    return {"ok": True}


@app.delete("/arguments/{aid}", tags=["responsabilité des propos"], summary="Supprimer son argument (auteur seul)")
def supprimer_argument(aid: int, m=Depends(moi), db=Depends(get_db)):
    s.supprimer_argument(db, m["id"], aid, maintenant())
    return {"ok": True}


@app.put("/reponses/{rid}", tags=["responsabilité des propos"], summary="Modifier sa réponse (auteur seul)")
def modifier_reponse(rid: int, b: Texte, m=Depends(moi), db=Depends(get_db)):
    s.modifier_reponse(db, m["id"], rid, b.texte, maintenant())
    return {"ok": True}


@app.delete("/reponses/{rid}", tags=["responsabilité des propos"], summary="Supprimer sa réponse (auteur seul)")
def supprimer_reponse(rid: int, m=Depends(moi), db=Depends(get_db)):
    s.supprimer_reponse(db, m["id"], rid, maintenant())
    return {"ok": True}


@app.put("/reponses/{rid}/contestation", tags=["arguments"], summary="L'auteur indique que la réponse ne le convainc pas")
def contestation(rid: int, b: Contestation, m=Depends(moi), db=Depends(get_db)):
    s.contester_reponse(db, m["id"], rid, b.contestee, maintenant())
    return {"ok": True}


@app.put("/arguments/{aid}/ralliement", tags=["arguments"], summary="Se rallier à un argument")
def ralliement(aid: int, b: Ralliement, m=Depends(moi), db=Depends(get_db)):
    s.rallier(db, m["id"], aid, b.actif, maintenant())
    return {"ok": True}


@app.post("/arguments/{aid}/regroupement", tags=["animation"], summary="Proposer un regroupement (animateur)")
def regroupement(aid: int, b: Regroupement, m=Depends(moi), db=Depends(get_db)):
    return {"id": s.proposer_regroupement(db, m["id"], aid, b.dans, maintenant())}


@app.post("/regroupements/{gid}/accord", tags=["arguments"], summary="Accepter un regroupement (auteurs des deux arguments)")
def accord(gid: int, m=Depends(moi), db=Depends(get_db)):
    s.accord_regroupement(db, m["id"], gid, maintenant())
    return {"ok": True}


@app.post("/arguments/{aid}/masquage", tags=["animation"], summary="Replier un message contraire à la charte (motif visible ; le texte reste lisible)")
def masquage(aid: int, b: Motif, m=Depends(moi), db=Depends(get_db)):
    s.masquer_argument(db, m["id"], aid, b.motif, maintenant())
    return {"ok": True}


@app.delete("/arguments/{aid}/masquage", tags=["animation"], summary="Rétablir un message replié (animateur)")
def retablir(aid: int, m=Depends(moi), db=Depends(get_db)):
    s.lever_masquage(db, m["id"], aid, maintenant())
    return {"ok": True}


# ----------------------------------------------------------------- frein d'urgence

@app.post("/propositions/{pid}/freins", tags=["frein d'urgence"], summary="Tirer le frein")
def frein(pid: int, b: NouveauFrein, m=Depends(moi), db=Depends(get_db)):
    return {"id": s.tirer_frein(db, m["id"], pid, b.type, b.motif, maintenant(), b.argument)}


@app.post("/freins/{fid}/soutiens", tags=["frein d'urgence"], summary="Soutenir un frein « ressenti »")
def soutien(fid: int, m=Depends(moi), db=Depends(get_db)):
    s.soutenir_frein(db, m["id"], fid, maintenant())
    return {"ok": True}


@app.post("/freins/{fid}/suite", tags=["frein d'urgence"], summary="Enregistrer la suite donnée à un frein (animateur)")
def suite(fid: int, b: Suite, m=Depends(moi), db=Depends(get_db)):
    s.noter_suite_frein(db, m["id"], fid, b.suite, maintenant())
    return {"ok": True}


# ----------------------------------------------------------------- clarification et constat (à la main)

@app.post("/propositions/{pid}/clarifications", tags=["clarification"], summary="Ouvrir un dossier de clarification (animateur)")
def ouvrir_clarification(pid: int, b: NouvelleClarification, m=Depends(moi), db=Depends(get_db)):
    return {"id": s.ouvrir_clarification(db, m["id"], pid, b.membre_id, maintenant())}


@app.get("/clarifications/{cid}", tags=["clarification"], summary="Dossier (personne concernée et animateurs)")
def get_dossier(cid: int, m=Depends(moi), db=Depends(get_db)):
    return s.dossier(db, m["id"], cid)


@app.post("/clarifications/{cid}/notes", tags=["clarification"], summary="Noter un échange, une reformulation ou une réponse")
def notes(cid: int, b: Note, m=Depends(moi), db=Depends(get_db)):
    s.ajouter_note(db, m["id"], cid, b.type, b.texte, maintenant())
    return {"ok": True}


@app.post("/clarifications/{cid}/constat", tags=["clarification"], summary="Enregistrer un constat de refus non décompté (animateur)")
def constat(cid: int, b: Motif, m=Depends(moi), db=Depends(get_db)):
    s.enregistrer_constat(db, m["id"], cid, b.motif, maintenant())
    return {"ok": True}


@app.post("/clarifications/{cid}/cloture", tags=["clarification"], summary="Clore le dossier sans constat (animateur)")
def cloture(cid: int, m=Depends(moi), db=Depends(get_db)):
    s.clore_clarification(db, m["id"], cid, maintenant())
    return {"ok": True}


# ----------------------------------------------------------------- groupes liés

@app.get("/annuaire", tags=["groupes liés"], summary="Trouver les groupes qui souhaitent se lier (inscription volontaire)")
def annuaire(espace_id: Optional[int] = None, q: Optional[str] = None, theme: Optional[str] = None, m=Depends(moi), db=Depends(get_db)):
    return s.annuaire(db, m["id"], espace_id, q, theme)


@app.get("/annuaire/themes", tags=["groupes liés"], summary="Thèmes de l'annuaire, du plus utilisé au moins utilisé")
def themes(m=Depends(moi), db=Depends(get_db)):
    return s.themes_annuaire(db)


@app.get("/espaces/{eid}/liaisons", tags=["groupes liés"], summary="Groupes liés, demandes reçues et envoyées")
def get_liaisons(eid: int, m=Depends(moi), db=Depends(get_db)):
    return s.liaisons(db, m["id"], eid)


@app.post("/espaces/{eid}/liaisons", tags=["groupes liés"], summary="Demander un lien à un groupe de l'annuaire (administrateur)")
def demander_liaison(eid: int, b: DemandeLiaison, m=Depends(moi), db=Depends(get_db)):
    return {"id": s.demander_liaison(db, m["id"], eid, b.cible_id, b.message, maintenant())}


@app.post("/liaisons/{lid}/reponse", tags=["groupes liés"], summary="Accepter ou refuser une demande de lien (administrateur du groupe sollicité)")
def repondre_liaison(lid: int, b: ReponseLiaison, m=Depends(moi), db=Depends(get_db)):
    s.repondre_liaison(db, m["id"], lid, b.accepter, maintenant())
    return {"ok": True}


@app.delete("/liaisons/{lid}", tags=["groupes liés"], summary="Annuler une demande envoyée ou mettre fin à un lien (l'un ou l'autre groupe)")
def rompre_liaison(lid: int, m=Depends(moi), db=Depends(get_db)):
    s.rompre_liaison(db, m["id"], lid, maintenant())
    return {"ok": True}


# ----------------------------------------------------------------- maintenance

@app.post("/maintenance/tick", tags=["maintenance"], summary="Fait avancer les délais (aussi exécuté chaque minute par le serveur)")
def tick(db=Depends(get_db)):
    return {"avances": s.tick(db)}


if DEV:
    @app.get("/dev/courriels", tags=["développement"], summary="Boîte d'envoi (mode développement seulement)")
    def courriels(db=Depends(get_db)):
        return [dict(r) for r in db.execute("SELECT * FROM courriels ORDER BY id DESC LIMIT 100")]


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
