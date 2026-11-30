"""MaCave - application Flask. Lancer : python app.py

Ce fichier est la COUCHE WEB. Son role :
  - definir les URL (les "routes") de l'application ;
  - lire les formulaires et les parametres d'URL ;
  - gerer la session (qui est connecte) ;
  - appeler la couche metier (macave_SGBD_SQLite) et afficher le resultat.
Regle importante : ce fichier ne contient AUCUNE regle de gestion. Des qu'il
faut decider si une operation est permise, il delegue aux classes metier.
"""

import os
# uuid : pour generer un nom de fichier unique pour les photos
import uuid
# wraps : pour ecrire proprement le decorateur @connexion_requise
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, session, flash, g

# On importe les classes et fonctions de la couche metier.
from macave_SGBD_SQLite import (DB, Utilisateur, Vin, Evaluation, TYPES_VIN, MaCaveError,
                                AccesInterditError, IntrouvableError, jeu_de_demonstration)

# dossier ou se trouve ce fichier (pour construire des chemins fiables)
BASE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__)
# Cle secrete : sert a signer les cookies de session. On la lit dans une variable
# d'environnement ; si absente, on en genere une aleatoire. Jamais ecrite en dur.
app.config["SECRET_KEY"] = os.environ.get("MACAVE_SECRET_KEY") or os.urandom(24).hex()
# taille maximale d'un envoi (4 Mo), ce qui limite la taille des photos
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024

# dossier ou sont stockees les etiquettes
DOSSIER_PHOTOS = os.path.join(BASE, "static", "uploads")
# cree le dossier s'il n'existe pas encore
os.makedirs(DOSSIER_PHOTOS, exist_ok=True)
# formats d'image autorises
EXTENSIONS_PHOTO = ["png", "jpg", "jpeg", "webp"]

# ouvre (ou cree) la base au demarrage
db = DB(os.path.join(BASE, "macave.db"))
# connexion partagee par toutes les routes
conn = db.conn

# Rend ces elements disponibles dans TOUS les templates (sans les repasser a chaque fois).
# la liste des types pour les menus deroulants
app.jinja_env.globals["types_vin"] = TYPES_VIN
# la fonction qui affiche la note, ex "15.0/20", ou le texte non evalue
app.jinja_env.globals["note_texte"] = Vin.formater_note


# ---------------------------------------------------------------------
# Outils
# ---------------------------------------------------------------------
@app.before_request
def charger_utilisateur():
    """S'execute AVANT chaque requete. Regarde la session : si un utilisateur est
    connecte, on le charge dans g.user et sa cave dans g.cave (g = objet global de
    la requete, accessible partout et dans les templates)."""
    g.user = None
    g.cave = None
    # un id d'utilisateur est present en session
    if "uid" in session:
        g.user = Utilisateur.obtenir_par_id(session["uid"], conn)
        if g.user is None:
            # id en session mais compte supprime : on nettoie la session
            session.clear()
        else:
            g.cave = g.user.cave()


def connexion_requise(f):
    """Decorateur : on le met au-dessus d'une route pour EXIGER d'etre connecte.
    Si personne n'est connecte, on redirige vers la page de connexion. C'est ca
    qui protege les pages, y compris quand on tape l'URL directement."""
    @wraps(f)
    def verifier(*args, **kwargs):
        if g.user is None:
            # pas connecte : on renvoie vers la connexion
            flash("Veuillez vous connecter.", "info")
            return redirect(url_for("connexion"))
        # connecte : on execute la vraie route
        return f(*args, **kwargs)
    return verifier


def enregistrer_photo(fichier):
    """Enregistre une photo d'etiquette envoyee via un formulaire.
    Renvoie le nom de fichier genere, ou None si aucune photo."""
    if not fichier or not fichier.filename:
        # champ vide : rien a faire
        return None
    # extension (apres le dernier point), en minuscules
    ext = fichier.filename.rsplit(".", 1)[-1].lower()
    if ext not in EXTENSIONS_PHOTO:
        # format non autorise
        raise MaCaveError("Photo : formats acceptés png, jpg, jpeg ou webp.")
    # nom unique aleatoire (evite d'ecraser un autre fichier)
    nom = uuid.uuid4().hex + "." + ext
    # on ecrit le fichier sur le disque
    fichier.save(os.path.join(DOSSIER_PHOTOS, nom))
    return nom


def vin_ou_404(vin_id):
    """Recupere un vin, ou leve une erreur "introuvable" (qui donnera une page 404)."""
    vin = Vin.obtenir_par_id(vin_id, conn)
    if vin is None:
        raise IntrouvableError("Ce vin n'existe pas dans le catalogue.")
    return vin


# ---------------------------------------------------------------------
# Erreurs
# ---------------------------------------------------------------------
# Quand une de nos erreurs metier remonte jusqu'ici sans etre attrapee, Flask
# appelle le gestionnaire correspondant et affiche une page propre avec le bon code HTTP.
@app.errorhandler(AccesInterditError)
def erreur_403(e):
    # 403 = interdit
    return render_template("erreur.html", code=403, message=str(e)), 403


@app.errorhandler(IntrouvableError)
def erreur_introuvable(e):
    # 404 = pas trouve
    return render_template("erreur.html", code=404, message=str(e)), 404


@app.errorhandler(404)
def erreur_404(e):
    return render_template("erreur.html", code=404, message="Cette page n'existe pas."), 404


@app.errorhandler(413)
def erreur_413(e):
    # 413 = envoi trop gros (photo au-dessus de la limite)
    return render_template("erreur.html", code=413, message="Fichier trop gros (4 Mo maximum)."), 413


# ---------------------------------------------------------------------
# Comptes
# ---------------------------------------------------------------------
@app.route("/inscription", methods=["GET", "POST"])
def inscription():
    """GET : affiche le formulaire. POST : cree le compte."""
    if g.user:
        # deja connecte : pas besoin de s'inscrire
        return redirect(url_for("index"))
    # le formulaire a ete soumis
    if request.method == "POST":
        f = request.form
        try:
            if f["mot_de_passe"] != f["confirmation"]:
                # les deux saisies doivent etre identiques
                raise MaCaveError("Les deux mots de passe ne correspondent pas.")
            u = Utilisateur(f["identifiant"], f["email"], conn=conn)
            # cree le compte + sa cave (couche metier)
            u.sauvegarder(f["mot_de_passe"])
            session.clear()
            # on connecte directement le nouvel utilisateur
            session["uid"] = u.id
            flash("Compte créé. Commencez par créer une étagère.", "succès")
            return redirect(url_for("etageres"))
        except MaCaveError as e:
            # erreur metier : on reaffiche le formulaire avec le message
            flash(str(e), "erreur")
    return render_template("inscription.html")


@app.route("/connexion", methods=["GET", "POST"])
def connexion():
    """Page de connexion."""
    if g.user:
        return redirect(url_for("index"))
    if request.method == "POST":
        u = Utilisateur.authentifier(request.form["identifiant"], request.form["mot_de_passe"], conn)
        if u:
            # identifiant + mot de passe corrects
            session.clear()
            # on memorise qui est connecte
            session["uid"] = u.id
            return redirect(url_for("index"))
        # message volontairement vague (on ne dit pas lequel est faux) : securite
        flash("Identifiant ou mot de passe incorrect.", "erreur")
    return render_template("connexion.html")


@app.route("/deconnexion", methods=["POST"])
def deconnexion():
    """Deconnexion : on vide la session. En POST uniquement (evite une
    deconnexion declenchee par un simple lien)."""
    session.clear()
    return redirect(url_for("connexion"))


@app.route("/profil", methods=["GET", "POST"])
@connexion_requise
def profil():
    """Modifier son email ou son mot de passe. Le champ cache 'action' dit lequel."""
    if request.method == "POST":
        f = request.form
        try:
            if f["action"] == "email":
                # cas 1 : changement d'email
                g.user.modifier_email(f["email"])
                flash("Adresse électronique modifiée.", "succès")
            else:
                # cas 2 : changement de mot de passe
                if not g.user.verifier_mot_de_passe(f["actuel"]):
                    # on redemande le mot de passe actuel par securite
                    raise MaCaveError("Le mot de passe actuel est incorrect.")
                if f["nouveau"] != f["confirmation"]:
                    raise MaCaveError("Les deux mots de passe ne correspondent pas.")
                g.user.changer_mot_de_passe(f["nouveau"])
                flash("Mot de passe modifié.", "succès")
            return redirect(url_for("profil"))
        except MaCaveError as e:
            flash(str(e), "erreur")
    return render_template("profil.html")


# ---------------------------------------------------------------------
# Accueil et etageres
# ---------------------------------------------------------------------
@app.route("/")
def index():
    """Page d'accueil : tableau de bord + etageres + 5 dernieres degustations."""
    if g.user is None:
        # pas connecte : on renvoie vers la connexion
        return redirect(url_for("connexion"))
    # [:5] : on ne garde que les 5 premieres lignes de l'historique
    return render_template("index.html", bord=g.cave.tableau_de_bord(),
                           etageres=g.cave.etageres(), recents=g.cave.historique()[:5])


@app.route("/etageres")
@connexion_requise
def etageres():
    """Liste de mes etageres."""
    return render_template("etageres.html", etageres=g.cave.etageres())


@app.route("/etageres/ajouter", methods=["POST"])
@connexion_requise
def ajouter_etagere():
    """Cree une etagere depuis le formulaire. La validation est dans la couche metier."""
    try:
        e = g.cave.creer_etagere(request.form["nom"], request.form["capacite"])
        flash("Étagère « " + e.nom + " » créée.", "succès")
    except MaCaveError as e:
        flash(str(e), "erreur")
    return redirect(url_for("etageres"))


# <int:etagere_id> : l'identifiant est lu directement dans l'URL, forcement entier
@app.route("/etageres/<int:etagere_id>")
@connexion_requise
def etagere(etagere_id):
    """Detail d'une etagere + son contenu. obtenir_etagere verifie que c'est la mienne (R1)."""
    e = g.cave.obtenir_etagere(etagere_id)
    return render_template("etagere.html", e=e, contenu=e.bouteilles())


@app.route("/etageres/<int:etagere_id>/renommer", methods=["POST"])
@connexion_requise
def renommer_etagere(etagere_id):
    try:
        # R1 (propriete) puis R2 (nom unique)
        g.cave.obtenir_etagere(etagere_id).renommer(request.form["nom"])
        flash("Étagère renommée.", "succès")
    except AccesInterditError:
        # un acces interdit remonte en page 403...
        raise
    except MaCaveError as e:
        # ...les autres erreurs sont affichees normalement
        flash(str(e), "erreur")
    return redirect(url_for("etagere", etagere_id=etagere_id))


@app.route("/etageres/<int:etagere_id>/capacite", methods=["POST"])
@connexion_requise
def capacite_etagere(etagere_id):
    try:
        # R4 est applique dans la methode modifier_capacite
        g.cave.obtenir_etagere(etagere_id).modifier_capacite(request.form["capacite"])
        flash("Capacité modifiée.", "succès")
    except AccesInterditError:
        raise
    except MaCaveError as e:
        flash(str(e), "erreur")
    return redirect(url_for("etagere", etagere_id=etagere_id))


@app.route("/etageres/<int:etagere_id>/supprimer", methods=["POST"])
@connexion_requise
def supprimer_etagere(etagere_id):
    try:
        # R5 : refuse si l'etagere n'est pas vide
        g.cave.supprimer_etagere(etagere_id)
        flash("Étagère supprimée.", "succès")
        return redirect(url_for("etageres"))
    except AccesInterditError:
        raise
    except MaCaveError as e:
        # ex : etagere non vide -> message explicite
        flash(str(e), "erreur")
        return redirect(url_for("etagere", etagere_id=etagere_id))


# ---------------------------------------------------------------------
# Stock et historique
# ---------------------------------------------------------------------
@app.route("/stock")
@connexion_requise
def stock():
    """Mes bouteilles en stock, avec recherche / filtre / tri lus dans l'URL (request.args)."""
    a = request.args
    # a.get("tri", "domaine") : valeur par defaut si le parametre est absent
    lignes = g.cave.bouteilles_en_stock(a.get("q"), a.get("type"), a.get("etagere"),
                                        a.get("tri", "domaine"), a.get("ordre", "asc"))
    return render_template("stock.html", lignes=lignes, etageres=g.cave.etageres())


@app.route("/bouteilles/<int:bouteille_id>/deplacer", methods=["POST"])
@connexion_requise
def deplacer(bouteille_id):
    try:
        # R1 (sur la bouteille et l'etagere) + R7 (capacite de destination)
        g.cave.deplacer_bouteille(bouteille_id, request.form["etagere"])
        flash("Bouteille déplacée.", "succès")
    except AccesInterditError:
        raise
    except MaCaveError as e:
        flash(str(e), "erreur")
    return redirect(url_for("stock"))


@app.route("/bouteilles/<int:bouteille_id>/archiver", methods=["GET", "POST"])
@connexion_requise
def archiver(bouteille_id):
    """GET : formulaire de degustation (note + commentaire). POST : archive la bouteille."""
    # R1 : la bouteille doit m'appartenir
    b = g.cave.obtenir_bouteille(bouteille_id)
    if not b.est_en_stock():
        # deja archivee : on ne propose pas le formulaire
        flash("Cette bouteille est déjà archivée.", "erreur")
        return redirect(url_for("historique"))
    if request.method == "POST":
        try:
            g.cave.archiver_bouteille(bouteille_id, request.form["note"], request.form.get("commentaire"))
            flash("Dégustation enregistrée.", "succès")
            return redirect(url_for("historique"))
        except MaCaveError as e:
            flash(str(e), "erreur")
    return render_template("archiver.html", b=b, vin=vin_ou_404(b.vin_id))


@app.route("/bouteilles/<int:bouteille_id>/retirer", methods=["POST"])
@connexion_requise
def retirer(bouteille_id):
    try:
        # R6 : retrait definitif, le vin reste au catalogue
        g.cave.retirer_bouteille(bouteille_id)
        flash("Bouteille retirée de la cave.", "succès")
    except AccesInterditError:
        raise
    except MaCaveError as e:
        flash(str(e), "erreur")
    return redirect(url_for("stock"))


@app.route("/historique")
@connexion_requise
def historique():
    """Historique de mes degustations, triable (par defaut : plus recentes d'abord)."""
    a = request.args
    lignes = g.cave.historique(a.get("q"), a.get("type"), a.get("tri", "date_sortie"), a.get("ordre", "desc"))
    return render_template("historique.html", lignes=lignes)


# ---------------------------------------------------------------------
# Catalogue des vins (partage)
# ---------------------------------------------------------------------
@app.route("/vins")
@connexion_requise
def vins():
    """Catalogue partage : visible par tous les utilisateurs connectes."""
    a = request.args
    lignes = Vin.catalogue(conn, a.get("q"), a.get("type"), a.get("tri", "domaine"), a.get("ordre", "asc"))
    return render_template("vins.html", lignes=lignes)


@app.route("/vins/nouveau", methods=["GET", "POST"])
@connexion_requise
def nouveau_vin():
    """Creer une nouvelle reference de vin. Si elle existe deja, on redirige vers
    la fiche existante au lieu de creer un doublon."""
    if request.method == "POST":
        f = request.form
        try:
            # l'objet Vin valide deja les champs a la construction
            v = Vin(f["domaine"], f["nom"], f["type"], f["millesime"], f["region"],
                    f.get("description", ""), conn=conn)
            # deja au catalogue ?
            existant = v.id_existant()
            if existant:
                flash("Cette référence existe déjà dans le catalogue.", "info")
                return redirect(url_for("vin", vin_id=existant))
            # on enregistre la photo seulement si c'est un nouveau vin
            v.photo = enregistrer_photo(request.files.get("photo"))
            v.sauvegarder()
            flash("Référence créée. Vous pouvez y ajouter des bouteilles.", "succès")
            return redirect(url_for("vin", vin_id=v.id))
        except MaCaveError as e:
            flash(str(e), "erreur")
    # on repasse f pour re-remplir le formulaire en cas d'erreur
    return render_template("nouveau_vin.html", f=request.form)


@app.route("/vins/<int:vin_id>")
@connexion_requise
def vin(vin_id):
    """Fiche d'un vin : infos, moyenne communautaire, evaluations de tous, et MES
    exemplaires en stock de ce vin uniquement (le reste reste prive)."""
    v = vin_ou_404(vin_id)
    # on filtre mon stock pour ne garder que les exemplaires de CE vin
    mes_exemplaires = [l for l in g.cave.bouteilles_en_stock() if l["vin_id"] == v.id]
    return render_template("vin.html", v=v, moyenne=v.note_moyenne(), evaluations=v.evaluations(),
                           exemplaires=mes_exemplaires, etageres=g.cave.etageres())


@app.route("/vins/<int:vin_id>/ajouter-bouteilles", methods=["POST"])
@connexion_requise
def ajouter_bouteilles(vin_id):
    """Ajoute N exemplaires identiques de ce vin sur une de mes etageres
    (tout ou rien, R3)."""
    f = request.form
    try:
        creees = g.cave.ajouter_bouteilles(vin_id, f["etagere"], f["quantite"], f["prix"])
        flash(str(len(creees)) + " bouteille(s) ajoutée(s).", "succès")
    except AccesInterditError:
        raise
    except MaCaveError as e:
        # ex : pas assez de place -> aucun ajout
        flash(str(e), "erreur")
    return redirect(url_for("vin", vin_id=vin_id))


@app.route("/evaluations/<int:evaluation_id>/modifier", methods=["GET", "POST"])
@connexion_requise
def modifier_evaluation(evaluation_id):
    """Modifier une evaluation. Double controle d'auteur (R12) : ici dans la route
    ET dans la methode metier ev.modifier()."""
    ev = Evaluation.obtenir_par_id(evaluation_id, conn)
    if ev is None:
        raise IntrouvableError("Évaluation introuvable.")
    if ev.auteur_id != g.user.id:
        # R12 : seul l'auteur peut modifier
        raise AccesInterditError("Vous ne pouvez modifier que vos propres évaluations.")
    if request.method == "POST":
        try:
            ev.modifier(request.form["note"], request.form.get("commentaire"), g.user.id)
            flash("Évaluation modifiée.", "succès")
            return redirect(url_for("vin", vin_id=ev.vin_id()))
        except MaCaveError as e:
            flash(str(e), "erreur")
    return render_template("evaluation.html", ev=ev, v=vin_ou_404(ev.vin_id()))


# Point d'entree : ne s'execute que si on lance "python app.py" directement.
if __name__ == "__main__":
    # charge les donnees de demo : alice / alice123 et bob / bob123
    jeu_de_demonstration(conn)
    # demarre le serveur local (http://127.0.0.1:5000)
    app.run(debug=True)
