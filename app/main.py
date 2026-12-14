import json
import os
import requests
from typing import Literal
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from app.securite import exiger_token, exiger_admin
# Il n'existe pas de transaction entre Docker et NetBox.
# Si Docker réussit mais que NetBox échoue, raise_for_status() remonte l'erreur.
# L'incohérence reste visible afin de pouvoir être détectée et corrigée manuellement.
from app.netbox_client import creer_vm, changer_statut, supprimer_vm

app = FastAPI()


class Conteneur(BaseModel):

    id: str

    name: str

    image: str

    state: str


class ConteneurACreer(BaseModel):

    name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")

    image: Literal[

        "nginx:alpine",

        "redis:alpine",

        "httpd:alpine"

    ]


class Alerte(BaseModel):

    alert: Literal["container_down"]

    container: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")


DOCKER_API_URL = os.environ.get(

    "DOCKER_API_URL",

    "http://127.0.0.1:2375"

)

SECRET_WEBHOOK = os.environ["WEBHOOK_SECRET"]
remediations = 0

@app.get("/health", summary="Vérifie que l'API répond")

def sante():

    return {"status": "ok"}

@app.get(

    "/containers",

    summary="Liste les conteneurs gérés",

    response_model=list[Conteneur],

    dependencies=[Depends(exiger_token)],
        responses={
        401: {"description": "Authentification requise"}
    }

)

def lister():

    filtre = {"label": ["adminapi.managed=true"]}

    reponse = requests.get(

        DOCKER_API_URL + "/containers/json",

        params={

            "all": "true",

            "filters": json.dumps(filtre)

        },

        timeout=5

    )

    reponse.raise_for_status()

    return [

        {

            "id": c["Id"],

            "name": c["Names"][0].lstrip("/"),

            "image": c["Image"],

            "state": c["State"]

        }

        for c in reponse.json()

    ]

@app.get(

    "/containers/{identifiant}",

    summary="Détail d'un conteneur géré",

    response_model=Conteneur,

    dependencies=[Depends(exiger_token)],
    responses={
        401: {"description": "Authentification requise"},
        404: {"description": "Conteneur inconnu ou non géré"},
    }
)

def lire(identifiant: str):

    reponse = requests.get(

        f"{DOCKER_API_URL}/containers/{identifiant}/json",

        timeout=5

    )



    if reponse.status_code == 404:

        raise HTTPException(

            status_code=404,

            detail="Conteneur inconnu"

        )


    reponse.raise_for_status()
    detail = reponse.json()
    labels = detail["Config"]["Labels"]

    if labels is None or labels.get("adminapi.managed") != "true":

        raise HTTPException(

            status_code=404,

            detail="Conteneur non géré"

        )



    return {

        "id": detail["Id"],

        "name": detail["Name"].lstrip("/"),

        "image": detail["Config"]["Image"],

        "state": detail["State"]["Status"]

    }


@app.post(

    "/containers",

    summary="Crée et démarre un conteneur",

    status_code=201,

    response_model=Conteneur,

    dependencies=[Depends(exiger_admin)],
    responses={
        401: {"description": "Authentification requise"},
        403: {"description": "Accès interdit"},
        409: {"description": "Conflit avec l'état actuel"}
    }

)

def creer(demande: ConteneurACreer):

    corps = {

        "Image": demande.image,

        "Labels": {

            "adminapi.managed": "true"

        }

    }

    reponse = requests.post(

        f"{DOCKER_API_URL}/containers/create",

        params={"name": demande.name},

        json=corps,

        timeout=10

    )

    if reponse.status_code == 409:

        raise HTTPException(

            status_code=409,

            detail="Nom de conteneur déjà utilisé"

        )

    reponse.raise_for_status()
    identifiant = reponse.json()["Id"]
    reponse = requests.post(

        f"{DOCKER_API_URL}/containers/{identifiant}/start",

        timeout=10

    )

    reponse.raise_for_status()

    creer_vm(demande.name)

    return lire(identifiant)


@app.post(

    "/containers/{identifiant}/stop",

    summary="Arrête un conteneur géré",

    response_model=Conteneur,

    dependencies=[Depends(exiger_admin)],
        responses={
        401: {"description": "Authentification requise"},
        403: {"description": "Accès interdit"},
        404: {"description": "Conteneur inconnu ou non géré"},
        409: {"description": "Conflit avec l'état actuel"}
    }

)

def arreter(identifiant: str):

    actuel = lire(identifiant)

    if actuel["state"] == "exited":

        raise HTTPException(

            status_code=409,

            detail="Conteneur déjà arrêté"

        )

    reponse = requests.post(

        f"{DOCKER_API_URL}/containers/{identifiant}/stop",

        params={"t": 2},

        timeout=30

    )

    if reponse.status_code == 304:

        raise HTTPException(

            status_code=409,

            detail="Conteneur déjà arrêté"

        )

    reponse.raise_for_status()

    changer_statut(actuel["name"], "offline")

    return lire(identifiant)

@app.post(

    "/containers/{identifiant}/start",

    summary="Démarre un conteneur géré",

    response_model=Conteneur,

    dependencies=[Depends(exiger_admin)],
        responses={
        401: {"description": "Authentification requise"},
        403: {"description": "Accès interdit"},
        404: {"description": "Conteneur inconnu ou non géré"},
        409: {"description": "Conflit avec l'état actuel"}
    }

)

def demarrer(identifiant: str):

    actuel = lire(identifiant)

    if actuel["state"] == "running":

        raise HTTPException(

            status_code=409,

            detail="Conteneur déjà démarré"

        )

    reponse = requests.post(

        f"{DOCKER_API_URL}/containers/{identifiant}/start",

        timeout=30

    )

    if reponse.status_code == 304:

        raise HTTPException(

            status_code=409,

            detail="Conteneur déjà démarré"

        )

    reponse.raise_for_status()

    changer_statut(actuel["name"], "active")

    return lire(identifiant)

@app.delete(

    "/containers/{identifiant}",

    summary="Supprime un conteneur",

    status_code=204,

    dependencies=[Depends(exiger_admin)],
        responses={
        401: {"description": "Authentification requise"},
        403: {"description": "Accès interdit"},
        404: {"description": "Conteneur inconnu ou non géré"}
    }

)

def supprimer(identifiant: str):

    actuel = lire(identifiant)
    reponse = requests.delete(

        f"{DOCKER_API_URL}/containers/{identifiant}",

        params={"force": "true"},

        timeout=30

    )

    reponse.raise_for_status()

    supprimer_vm(actuel["name"])

    return Response(status_code=204)

@app.post(

    "/webhooks/alerts",

    summary="Reçoit une alerte et redémarre le conteneur visé",

    status_code=202,
        responses={
        401: {"description": "Secret de webhook absent ou faux"},
        404: {"description": "Conteneur inconnu ou non géré"}
    }

)

def recevoir_alerte(

    alerte: Alerte,

    x_webhook_secret: str | None = Header(default=None)

):
    global remediations 

    if x_webhook_secret != SECRET_WEBHOOK:

        raise HTTPException(

            status_code=401,

            detail="Secret de webhook absent ou faux"

        )

    actuel = lire(alerte.container)

    if actuel["state"] != "running":

        reponse = requests.post(

            f"{DOCKER_API_URL}/containers/{actuel['id']}/start",

            timeout=30

        )

        reponse.raise_for_status()

        changer_statut(actuel["name"], "active")
        remediations += 1 

    return lire(alerte.container)

@app.get(
    "/metrics",
    summary="Métriques au format Prometheus",
    response_class=PlainTextResponse
)
def metriques():
    conteneurs = lister()
    demarres = sum(1 for c in conteneurs if c["state"] == "running")
    arretes = sum(1 for c in conteneurs if c["state"] == "exited")
    return f"""# HELP adminapi_containers Nombre de conteneurs gérés, par état.
# TYPE adminapi_containers gauge
adminapi_containers{{state="running"}} {demarres}
adminapi_containers{{state="exited"}} {arretes}
# HELP adminapi_remediations_total Redémarrages déclenchés par une alerte.
# TYPE adminapi_remediations_total counter
adminapi_remediations_total {remediations}
"""