"""MaCave - classes metier + acces a la base SQLite.

Ce fichier est le COEUR du projet (la couche metier). Il contient :
  - les classes qui representent les concepts du sujet
    (Utilisateur, Etagere, Vin, Bouteille, Evaluation, Cave) ;
  - les regles de gestion R1 a R12 (ce sont ces methodes qui acceptent
    ou refusent une operation) ;
  - l'acces a la base de donnees SQLite.
Il ne connait rien du web (pas de Flask ici) : on peut donc le tester tout seul,
ce que fait test_macave.py.
"""

# sqlite3 : base de donnees integree a Python, stockee dans un simple fichier
import sqlite3
# date : pour recuperer la date du jour (ajout / sortie d'une bouteille)
from datetime import date
# generate_password_hash / check_password_hash : hachage securise des mots de passe
from werkzeug.security import generate_password_hash, check_password_hash

# Liste blanche des types de vin autorises. Sert a valider les saisies.
TYPES_VIN = ["rouge", "blanc", "rosé", "effervescent"]


# ---------------------------------------------------------------------
# Erreurs
# ---------------------------------------------------------------------
# On cree nos propres types d'erreurs. Avantage : la couche web peut les
# attraper (try/except) et afficher le message a l'utilisateur, sans planter.
class MaCaveError(Exception):
    """Erreur metier : le message est affiche tel quel a l'utilisateur."""

class AccesInterditError(MaCaveError):
    """Tentative d'acces aux donnees d'un autre utilisateur (R1, R12)."""

class IntrouvableError(MaCaveError):
    """Identifiant qui n'existe pas."""


# ---------------------------------------------------------------------
# Fonctions utilitaires (validation des saisies venant des formulaires)
# ---------------------------------------------------------------------
def entier_positif(valeur, champ):
    """Verifie qu'une valeur est un entier strictement positif (> 0).
    Sert pour la capacite d'une etagere et la quantite de bouteilles."""
    try:
        # str(...).strip() enleve les espaces, puis int(...) convertit en entier
        n = int(str(valeur).strip())
    except ValueError:
        # exemple : l'utilisateur a tape "abc"
        raise MaCaveError(champ + " doit être un entier strictement positif.")
    if n <= 0:
        # 0 ou negatif : refuse
        raise MaCaveError(champ + " doit être un entier strictement positif.")
    return n


def lire_prix(valeur):
    """Convertit une saisie en prix (nombre a virgule >= 0)."""
    try:
        # replace(",", ".") : on accepte la virgule francaise, ex "12,50"
        prix = float(str(valeur).strip().replace(",", "."))
    except ValueError:
        raise MaCaveError("Le prix d'achat doit être un nombre.")
    if prix < 0:
        # un prix negatif n'a pas de sens
        raise MaCaveError("Le prix d'achat ne peut pas être négatif.")
    return prix


def lire_note(valeur):
    """Convertit une saisie en note de degustation (entier entre 0 et 20)."""
    try:
        note = int(str(valeur).strip())
    except ValueError:
        raise MaCaveError("La note doit être un entier entre 0 et 20.")
    if note < 0 or note > 20:
        # bornes imposees par le sujet
        raise MaCaveError("La note doit être un entier entre 0 et 20.")
    return note


def lire_id(valeur):
    """Convertit un identifiant (venant de l'URL ou d'un formulaire) en entier.
    Si ce n'est pas un nombre, l'element est considere comme introuvable."""
    try:
        return int(valeur)
    except (TypeError, ValueError):
        raise IntrouvableError("Élément introuvable.")


def filtre_recherche(recherche, type_vin):
    """Construit le morceau de clause WHERE commun aux recherches de vins.
    Renvoie un couple (texte SQL, liste des parametres).

    IMPORTANT : on n'ecrit jamais la saisie de l'utilisateur dans le texte SQL.
    On met des "?" dans le SQL et on passe les valeurs a part : c'est la
    requete parametree, la protection contre l'injection SQL."""
    sql, params = "", []
    # si l'utilisateur a tape quelque chose dans la recherche
    if recherche and recherche.strip():
        # on cherche dans le nom OU le domaine
        sql += " AND (v.nom LIKE ? OR v.domaine LIKE ?)"
        # "%mot%" veut dire "contient mot" ; deux fois (un par ?)
        params += ["%" + recherche.strip() + "%"] * 2
    # si un type est selectionne
    if type_vin:
        sql += " AND v.type = ?"
        params.append(type_vin)
    return sql, params


def clause_tri(tri, ordre, colonnes, defaut):
    """Construit la clause ORDER BY (le tri).

    Securite : le nom de colonne ne vient pas directement de l'utilisateur.
    On le cherche dans le dictionnaire "colonnes" (liste blanche) ; si la cle
    demandee n'existe pas, on retombe sur la colonne par defaut. Impossible
    donc d'injecter du SQL via le parametre de tri.

    "(col IS NULL)" trie en premier : met les valeurs absentes (NULL) toujours
    a la fin, dans les deux sens de tri."""
    # liste blanche : une cle inconnue retombe sur la colonne par defaut
    col = colonnes.get(tri, colonnes[defaut])
    # decroissant si demande, sinon croissant
    sens = "DESC" if ordre == "desc" else "ASC"
    # COLLATE NOCASE : tri sans tenir compte de la casse (majuscules/minuscules)
    return " ORDER BY (" + col + " IS NULL), " + col + " COLLATE NOCASE " + sens


# Sous-requete SQL reutilisee : moyenne communautaire d'un vin.
# Elle fait la moyenne (AVG) des notes de TOUTES les evaluations liees aux
# bouteilles de ce vin (v = la table vin de la requete qui l'utilise).
NOTE_MOYENNE = """(SELECT AVG(e2.note) FROM evaluation e2
                   JOIN bouteille b2 ON b2.id = e2.bouteille_id WHERE b2.vin_id = v.id)"""


# ---------------------------------------------------------------------
# Base de donnees
# ---------------------------------------------------------------------
class DB:
    """Gere la connexion SQLite et cree les tables au premier lancement."""
    def __init__(self, chemin="macave.db"):
        # check_same_thread=False : la meme connexion peut servir plusieurs requetes web
        self.conn = sqlite3.connect(chemin, check_same_thread=False)
        # row_factory = Row : permet d'acceder aux colonnes par leur nom, ex row["nom"]
        self.conn.row_factory = sqlite3.Row
        # active le respect des cles etrangeres (desactive par defaut dans SQLite !)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.creer_tables()

    def creer_tables(self):
        """Cree les 6 tables si elles n'existent pas deja.
        Une bonne partie de l'integrite des donnees est garantie ICI, par la
        base elle-meme, grace aux contraintes (CHECK, UNIQUE, cles etrangeres)."""
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS utilisateur (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            -- identifiant unique (un seul compte par identifiant)
            identifiant TEXT NOT NULL UNIQUE,
            email TEXT NOT NULL,
            -- on stocke le HACHAGE, jamais le mot de passe en clair
            mot_de_passe_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cave (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            -- UNIQUE : une seule cave par utilisateur (relation 1-1)
            utilisateur_id INTEGER NOT NULL UNIQUE REFERENCES utilisateur(id)
        );
        CREATE TABLE IF NOT EXISTS etagere (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cave_id INTEGER NOT NULL REFERENCES cave(id),
            -- NOCASE : "Salon" et "salon" seront consideres identiques
            nom TEXT NOT NULL COLLATE NOCASE,
            -- capacite toujours strictement positive
            capacite_max INTEGER NOT NULL CHECK (capacite_max > 0),
            -- R2 : noms d'etageres uniques AU SEIN d'une meme cave
            UNIQUE (cave_id, nom)
        );
        CREATE TABLE IF NOT EXISTS vin (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domaine TEXT NOT NULL,
            nom TEXT NOT NULL,
            -- seuls ces 4 types sont acceptes
            type TEXT NOT NULL CHECK (type IN ('rouge','blanc','rosé','effervescent')),
            millesime INTEGER NOT NULL,
            region TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            -- nom du fichier image (peut etre vide)
            photo TEXT,
            -- cle anti-doublon : empeche deux fois le meme vin
            cle_identite TEXT NOT NULL UNIQUE
        );
        CREATE TABLE IF NOT EXISTS bouteille (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            -- quelle REFERENCE de vin (plusieurs bouteilles pour 1 vin)
            vin_id INTEGER NOT NULL REFERENCES vin(id),
            -- a qui elle appartient
            cave_id INTEGER NOT NULL REFERENCES cave(id),
            -- ou elle est rangee (NULL si archivee)
            etagere_id INTEGER REFERENCES etagere(id),
            prix_achat REAL NOT NULL CHECK (prix_achat >= 0),
            date_ajout TEXT NOT NULL,
            -- date de degustation (NULL tant qu'elle est en stock)
            date_sortie TEXT,
            statut TEXT NOT NULL CHECK (statut IN ('en_stock','archivee')),
            -- Coherence statut/emplacement :
            -- en stock => sur une etagere ; archivee => sans etagere
            CHECK ((statut = 'en_stock' AND etagere_id IS NOT NULL)
                OR (statut = 'archivee' AND etagere_id IS NULL))
        );
        CREATE TABLE IF NOT EXISTS evaluation (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            -- UNIQUE : une evaluation par bouteille archivee (R11)
            bouteille_id INTEGER NOT NULL UNIQUE REFERENCES bouteille(id),
            auteur_id INTEGER NOT NULL REFERENCES utilisateur(id),
            -- note bornee aussi cote base
            note INTEGER NOT NULL CHECK (note BETWEEN 0 AND 20),
            commentaire TEXT,
            date TEXT NOT NULL
        );
        """)
        # on valide la creation des tables
        self.conn.commit()


# ---------------------------------------------------------------------
# Utilisateur
# ---------------------------------------------------------------------
class Utilisateur:
    """Un compte. Responsable de l'inscription, l'authentification et le profil."""
    def __init__(self, identifiant, email, id=None, mot_de_passe_hash=None, conn=None):
        # None tant que le compte n'est pas enregistre en base
        self.id = id
        # (x or "") : si None, devient "" ; .strip() enleve les espaces autour
        self.identifiant = (identifiant or "").strip()
        self.email = (email or "").strip()
        self.mot_de_passe_hash = mot_de_passe_hash
        # la connexion a la base, passee a l'objet
        self.conn = conn

    @staticmethod
    def verifier_email(email):
        """Validation volontairement simple : il faut un '@' pas au debut ni a la fin."""
        if "@" not in email or email.startswith("@") or email.endswith("@"):
            raise MaCaveError("Adresse électronique invalide.")

    @staticmethod
    def hacher(mot_de_passe):
        """Transforme le mot de passe en hachage securise (impossible a relire).
        Exige au moins 6 caracteres."""
        if not mot_de_passe or len(mot_de_passe) < 6:
            raise MaCaveError("Le mot de passe doit contenir au moins 6 caractères.")
        # fonction de Werkzeug : ajoute un "sel" aleatoire puis hache
        return generate_password_hash(mot_de_passe)

    def sauvegarder(self, mot_de_passe):
        """Cree le compte ET sa cave privee dans UNE SEULE transaction.
        'with self.conn:' veut dire : tout reussit, ou rien n'est ecrit
        (pas de compte sans cave si quelque chose plante au milieu)."""
        if not self.identifiant:
            raise MaCaveError("L'identifiant est obligatoire.")
        self.verifier_email(self.email)
        # on hache le mot de passe AVANT de l'enregistrer
        self.mot_de_passe_hash = self.hacher(mot_de_passe)
        try:
            # debut de transaction : commit automatique a la fin, annulation si erreur
            with self.conn:
                cur = self.conn.execute(
                    "INSERT INTO utilisateur (identifiant, email, mot_de_passe_hash) VALUES (?,?,?)",
                    (self.identifiant, self.email, self.mot_de_passe_hash))
                # on recupere l'id genere automatiquement par la base
                self.id = cur.lastrowid
                # on cree sa cave dans la meme transaction
                self.conn.execute("INSERT INTO cave (utilisateur_id) VALUES (?)", (self.id,))
        except sqlite3.IntegrityError:
            # violation du UNIQUE sur identifiant : l'identifiant est deja pris
            raise MaCaveError("Un compte possède déjà cet identifiant.")

    def verifier_mot_de_passe(self, mot_de_passe):
        """Compare un mot de passe saisi au hachage stocke (renvoie True/False)."""
        return check_password_hash(self.mot_de_passe_hash, mot_de_passe)

    def changer_mot_de_passe(self, mot_de_passe):
        # valide (>= 6 caracteres) et hache le nouveau mot de passe
        nouveau_hash = self.hacher(mot_de_passe)
        with self.conn:
            self.conn.execute("UPDATE utilisateur SET mot_de_passe_hash=? WHERE id=?",
                              (nouveau_hash, self.id))
        # on met aussi a jour l'objet en memoire
        self.mot_de_passe_hash = nouveau_hash

    def modifier_email(self, email):
        email = (email or "").strip()
        self.verifier_email(email)
        with self.conn:
            self.conn.execute("UPDATE utilisateur SET email=? WHERE id=?", (email, self.id))
        self.email = email

    @classmethod
    def depuis_ligne(cls, row, conn):
        """Reconstruit un objet Utilisateur a partir d'une ligne lue en base.
        (classmethod = constructeur alternatif ; 'cls' est la classe Utilisateur.)"""
        return cls(row["identifiant"], row["email"], row["id"], row["mot_de_passe_hash"], conn)

    @classmethod
    def obtenir_par_id(cls, id, conn):
        """Va chercher un utilisateur par son id. Renvoie None s'il n'existe pas."""
        row = conn.execute("SELECT * FROM utilisateur WHERE id=?", (id,)).fetchone()
        return cls.depuis_ligne(row, conn) if row else None

    @classmethod
    def authentifier(cls, identifiant, mot_de_passe, conn):
        """Connexion : renvoie l'utilisateur si identifiant ET mot de passe sont
        corrects, sinon None (on ne dit pas lequel des deux est faux, par securite)."""
        row = conn.execute("SELECT * FROM utilisateur WHERE identifiant=?",
                           ((identifiant or "").strip(),)).fetchone()
        if row is None:
            # identifiant inconnu
            return None
        u = cls.depuis_ligne(row, conn)
        # on verifie le mot de passe ici
        return u if u.verifier_mot_de_passe(mot_de_passe) else None

    def cave(self):
        """Renvoie l'objet Cave de cet utilisateur (porte d'entree de ses donnees privees)."""
        row = self.conn.execute("SELECT id FROM cave WHERE utilisateur_id=?", (self.id,)).fetchone()
        return Cave(self.id, row["id"], self.conn)


# ---------------------------------------------------------------------
# Etagere
# ---------------------------------------------------------------------
class Etagere:
    """Une etagere d'une cave. Porte les regles de capacite (R3, R4, R5)."""
    def __init__(self, nom, capacite_max, cave_id, id=None, conn=None):
        nom = (nom or "").strip()
        if not nom:
            # nom obligatoire
            raise MaCaveError("Le nom de l'étagère est obligatoire.")
        self.id = id
        self.nom = nom
        # valide : entier strictement positif
        self.capacite_max = entier_positif(capacite_max, "La capacité")
        self.cave_id = cave_id
        self.conn = conn

    @classmethod
    def depuis_ligne(cls, row, conn):
        """Reconstruit une Etagere a partir d'une ligne de la base."""
        return cls(row["nom"], row["capacite_max"], row["cave_id"], row["id"], conn)

    def sauvegarder(self):
        try:
            with self.conn:
                cur = self.conn.execute(
                    "INSERT INTO etagere (cave_id, nom, capacite_max) VALUES (?,?,?)",
                    (self.cave_id, self.nom, self.capacite_max))
                self.id = cur.lastrowid
        except sqlite3.IntegrityError:
            # R2 : le UNIQUE (cave_id, nom) a ete viole, le nom existe deja
            raise MaCaveError("Une étagère « " + self.nom + " » existe déjà dans votre cave.")

    def occupation(self):
        """Nombre de bouteilles EN STOCK sur cette etagere (les archivees ne comptent pas).
        Calcule a la demande par un COUNT : jamais stocke, donc jamais faux."""
        return self.conn.execute(
            "SELECT COUNT(*) FROM bouteille WHERE etagere_id=? AND statut='en_stock'",
            (self.id,)).fetchone()[0]

    def places_libres(self):
        """Places restantes = capacite - occupation actuelle."""
        return self.capacite_max - self.occupation()

    def peut_accueillir(self, n):
        """Dit si on peut encore ajouter n bouteilles sans depasser la capacite (R3)."""
        return n <= self.places_libres()

    def bouteilles(self):
        """Liste des bouteilles en stock sur cette etagere, avec les infos du vin."""
        return self.conn.execute("""
            SELECT b.id AS bouteille_id, b.prix_achat, v.id AS vin_id,
                   v.domaine, v.nom, v.type, v.millesime, v.region
            FROM bouteille b JOIN vin v ON v.id = b.vin_id
            WHERE b.etagere_id=? AND b.statut='en_stock'
            ORDER BY v.domaine COLLATE NOCASE, v.nom COLLATE NOCASE, b.id""", (self.id,)).fetchall()

    def renommer(self, nom):
        nom = (nom or "").strip()
        if not nom:
            raise MaCaveError("Le nom de l'étagère est obligatoire.")
        try:
            with self.conn:
                self.conn.execute("UPDATE etagere SET nom=? WHERE id=?", (nom, self.id))
        except sqlite3.IntegrityError:
            # R2 : nom deja pris dans cette cave
            raise MaCaveError("Une étagère « " + nom + " » existe déjà dans votre cave.")
        self.nom = nom

    def modifier_capacite(self, capacite):
        """R4 : on ne peut PAS reduire la capacite en dessous du nombre de
        bouteilles deja presentes."""
        capacite = entier_positif(capacite, "La capacité")
        occ = self.occupation()
        if capacite < occ:
            # R4 : refuse
            raise MaCaveError("Capacité minimale : " + str(occ) + " (bouteilles actuellement stockées).")
        with self.conn:
            self.conn.execute("UPDATE etagere SET capacite_max=? WHERE id=?", (capacite, self.id))
        self.capacite_max = capacite

    def supprimer(self):
        """R5 : interdit de supprimer une etagere qui contient encore des bouteilles."""
        occ = self.occupation()
        if occ > 0:
            # R5 : refuse, on explique pourquoi
            raise MaCaveError("L'étagère « " + self.nom + " » contient encore " + str(occ) +
                              " bouteille(s) : déplacez-les ou retirez-les d'abord.")
        with self.conn:
            self.conn.execute("DELETE FROM etagere WHERE id=?", (self.id,))


# ---------------------------------------------------------------------
# Vin : reference du catalogue partage
# ---------------------------------------------------------------------
class Vin:
    """Une REFERENCE de vin (ligne du catalogue commun). A ne pas confondre avec
    Bouteille, qui est un exemplaire physique. Un Vin = une reference ; plusieurs
    Bouteilles peuvent pointer vers le meme Vin."""
    # Dictionnaire = liste blanche des colonnes de tri autorisees (voir clause_tri).
    COLONNES_TRI = {"domaine": "v.domaine", "nom": "v.nom", "type": "v.type",
                    "millesime": "v.millesime", "region": "v.region",
                    "note_moyenne": NOTE_MOYENNE}

    def __init__(self, domaine, nom, type, millesime, region,
                 description="", photo=None, id=None, conn=None):
        # " ".join(x.split()) : reduit les espaces multiples a un seul et enleve
        # ceux du debut/fin ("  Chateau   X " devient "Chateau X"). Utile anti-doublon.
        self.domaine = " ".join((domaine or "").split())
        self.nom = " ".join((nom or "").split())
        self.region = " ".join((region or "").split())
        if not (self.domaine and self.nom and self.region):
            # ces trois champs sont obligatoires
            raise MaCaveError("Domaine, nom et région sont obligatoires.")
        # type en minuscules pour pouvoir le comparer a la liste
        self.type = str(type).strip().lower()
        if self.type not in TYPES_VIN:
            # doit faire partie des 4 types connus
            raise MaCaveError("Type de vin invalide (rouge, blanc, rosé ou effervescent).")
        try:
            self.millesime = int(str(millesime).strip())
        except ValueError:
            raise MaCaveError("Le millésime doit être un nombre entier.")
        # garde-fou sur l'annee (entre 1800 et l'annee prochaine)
        if self.millesime < 1800 or self.millesime > date.today().year + 1:
            raise MaCaveError("Millésime hors limites.")
        self.description = description or ""
        self.photo = photo
        self.id = id
        self.conn = conn

    @staticmethod
    def normaliser(texte):
        """Normalise un texte pour comparer deux vins : espaces multiples reduits
        et casse ignoree (casefold = minuscules, version robuste pour les accents)."""
        return " ".join(texte.split()).casefold()

    def cle_identite(self):
        """Fabrique la CLE D'IDENTITE d'un vin = ce qui le rend unique.
        Composee du domaine, nom, type, millesime et region (PAS le prix ni la
        description). Deux vins qui donnent la meme cle sont consideres identiques.
        C'est ca qui evite les doublons dus aux espaces et a la casse."""
        return "|".join([self.normaliser(self.domaine), self.normaliser(self.nom), self.type,
                         str(self.millesime), self.normaliser(self.region)])

    def id_existant(self):
        """Renvoie l'id du vin s'il est DEJA dans le catalogue (meme cle d'identite),
        sinon None."""
        row = self.conn.execute("SELECT id FROM vin WHERE cle_identite=?",
                                (self.cle_identite(),)).fetchone()
        return row["id"] if row else None

    def sauvegarder(self):
        """Enregistre la reference. Si elle existe deja (doublon), on ne cree rien
        et on renvoie simplement l'id de l'existante : catalogue sans doublon."""
        existant = self.id_existant()
        if existant:
            # deja au catalogue : on reutilise l'id existant
            self.id = existant
            return self.id
        with self.conn:
            cur = self.conn.execute(
                """INSERT INTO vin (domaine, nom, type, millesime, region, description, photo, cle_identite)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (self.domaine, self.nom, self.type, self.millesime, self.region,
                 self.description, self.photo, self.cle_identite()))
            self.id = cur.lastrowid
        return self.id

    def note_moyenne(self):
        """Moyenne communautaire des evaluations de ce vin (R9, R10).
        Renvoie None s'il n'y a aucune evaluation (ce qui s'affichera non evalue)."""
        return self.conn.execute("""
            SELECT AVG(e.note) FROM evaluation e JOIN bouteille b ON b.id = e.bouteille_id
            WHERE b.vin_id=?""", (self.id,)).fetchone()[0]

    @staticmethod
    def formater_note(note):
        """Transforme la moyenne en texte affichable :
        le texte non evalue si None, sinon par exemple 15.0/20."""
        if note is None:
            # sujet : afficher le texte non evalue, pas zero
            return "Non évalué"
        # une decimale apres la virgule
        return "%.1f/20" % note

    def evaluations(self):
        """Toutes les evaluations communautaires de ce vin (visibles par tous).
        On ne renvoie RIEN sur la cave de l'auteur : la publication d'une note ne
        revele pas le stock prive."""
        return self.conn.execute("""
            SELECT e.id AS evaluation_id, e.note, e.commentaire, e.date,
                   e.auteur_id, u.identifiant AS auteur
            FROM evaluation e
            JOIN bouteille b ON b.id = e.bouteille_id
            JOIN utilisateur u ON u.id = e.auteur_id
            WHERE b.vin_id=? ORDER BY e.date DESC, e.id DESC""", (self.id,)).fetchall()

    @classmethod
    def obtenir_par_id(cls, id, conn):
        """Recharge un Vin depuis la base par son id (None s'il n'existe pas)."""
        r = conn.execute("SELECT * FROM vin WHERE id=?", (id,)).fetchone()
        if r is None:
            return None
        return cls(r["domaine"], r["nom"], r["type"], r["millesime"], r["region"],
                   r["description"], r["photo"], r["id"], conn)

    @classmethod
    def catalogue(cls, conn, recherche=None, type_vin=None, tri="domaine", ordre="asc"):
        """Liste du catalogue partage, avec recherche, filtre par type et tri.
        On assemble le SQL par morceaux (filtre + tri), tous parametres."""
        filtre, params = filtre_recherche(recherche, type_vin)
        # "WHERE 1=1" : astuce qui permet d'ajouter facilement des "AND ..." ensuite
        sql = "SELECT v.*, " + NOTE_MOYENNE + " AS note_moyenne FROM vin v WHERE 1=1" + filtre
        sql += clause_tri(tri, ordre, cls.COLONNES_TRI, "domaine") + ", v.id"
        return conn.execute(sql, params).fetchall()


# ---------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------
class Evaluation:
    """Une note + un commentaire laisses lors d'une degustation (archivage).
    Liee a un auteur, un vin et une bouteille archivee (R11)."""
    def __init__(self, bouteille_id, auteur_id, note, commentaire=None,
                 date_eval=None, id=None, conn=None):
        self.id = id
        self.bouteille_id = bouteille_id
        self.auteur_id = auteur_id
        # valide la note (entre 0 et 20)
        self.note = lire_note(note)
        # commentaire vide devient None (il est facultatif)
        self.commentaire = (commentaire or "").strip() or None
        # date du jour par defaut, au format AAAA-MM-JJ
        self.date = date_eval or date.today().isoformat()
        self.conn = conn

    def sauvegarder(self):
        """Insere l'evaluation. ATTENTION : pas de commit ici volontairement.
        C'est l'appelant (Bouteille.archiver) qui gere la transaction, pour que
        archivage + evaluation forment UN SEUL tout (atomique)."""
        cur = self.conn.execute(
            "INSERT INTO evaluation (bouteille_id, auteur_id, note, commentaire, date) VALUES (?,?,?,?,?)",
            (self.bouteille_id, self.auteur_id, self.note, self.commentaire, self.date))
        self.id = cur.lastrowid

    def modifier(self, note, commentaire, utilisateur_id):
        """R12 : un utilisateur ne peut modifier QUE ses propres evaluations.
        On verifie que celui qui demande est bien l'auteur."""
        if utilisateur_id != self.auteur_id:
            # R12 : ce n'est pas l'auteur, donc refuse
            raise AccesInterditError("Vous ne pouvez modifier que vos propres évaluations.")
        note = lire_note(note)
        commentaire = (commentaire or "").strip() or None
        with self.conn:
            self.conn.execute("UPDATE evaluation SET note=?, commentaire=? WHERE id=?",
                              (note, commentaire, self.id))
        self.note = note
        self.commentaire = commentaire

    def vin_id(self):
        """Retrouve le vin concerne en passant par la bouteille evaluee."""
        return self.conn.execute("SELECT vin_id FROM bouteille WHERE id=?",
                                 (self.bouteille_id,)).fetchone()["vin_id"]

    @classmethod
    def obtenir_par_id(cls, id, conn):
        """Recharge une Evaluation depuis la base (None si elle n'existe pas)."""
        r = conn.execute("SELECT * FROM evaluation WHERE id=?", (id,)).fetchone()
        if r is None:
            return None
        return cls(r["bouteille_id"], r["auteur_id"], r["note"], r["commentaire"],
                   r["date"], r["id"], conn)


# ---------------------------------------------------------------------
# Bouteille : un exemplaire physique d'un vin
# ---------------------------------------------------------------------
class Bouteille:
    """Un EXEMPLAIRE physique d'un vin, detenu par un utilisateur.
    Porte les regles de deplacement, d'archivage et de retrait (R6, R7, R8)."""
    def __init__(self, vin_id, cave_id, etagere_id, prix_achat, date_ajout=None,
                 id=None, statut="en_stock", date_sortie=None, conn=None):
        self.id = id
        # vers quelle reference de vin
        self.vin_id = vin_id
        # a quelle cave (donc a quel utilisateur)
        self.cave_id = cave_id
        # None quand elle est archivee
        self.etagere_id = etagere_id
        # prix propre a CET exemplaire
        self.prix_achat = lire_prix(prix_achat)
        self.date_ajout = date_ajout or date.today().isoformat()
        # date de degustation (None tant qu'en stock)
        self.date_sortie = date_sortie
        # 'en_stock' ou 'archivee'
        self.statut = statut
        self.conn = conn

    @classmethod
    def depuis_ligne(cls, row, conn):
        """Reconstruit une Bouteille depuis une ligne de la base."""
        return cls(row["vin_id"], row["cave_id"], row["etagere_id"], row["prix_achat"],
                   row["date_ajout"], row["id"], row["statut"], row["date_sortie"], conn)

    def est_en_stock(self):
        """True si la bouteille est encore en stock (pas archivee)."""
        return self.statut == "en_stock"

    def sauvegarder(self):
        """Insere la bouteille en stock. Pas de commit ici : l'appelant
        (Cave.ajouter_bouteilles) gere la transaction pour un ajout tout-ou-rien."""
        cur = self.conn.execute(
            """INSERT INTO bouteille (vin_id, cave_id, etagere_id, prix_achat, date_ajout, statut)
               VALUES (?,?,?,?,?, 'en_stock')""",
            (self.vin_id, self.cave_id, self.etagere_id, self.prix_achat, self.date_ajout))
        self.id = cur.lastrowid

    def deplacer(self, etagere):
        """Deplace la bouteille vers une autre etagere (R7 : respecte la capacite)."""
        if not self.est_en_stock():
            # une bouteille archivee ne se deplace pas
            raise MaCaveError("Une bouteille archivée ne peut pas être déplacée.")
        if etagere.id == self.etagere_id:
            # deja sur cette etagere : rien a faire
            raise MaCaveError("La bouteille est déjà sur cette étagère.")
        if not etagere.peut_accueillir(1):
            # R7 : l'etagere de destination est pleine
            raise MaCaveError("L'étagère « " + etagere.nom + " » est pleine.")
        # changement d'etagere = une seule ecriture
        with self.conn:
            self.conn.execute("UPDATE bouteille SET etagere_id=? WHERE id=?", (etagere.id, self.id))
        self.etagere_id = etagere.id

    def archiver(self, note, commentaire=None):
        """Degustation : la bouteille quitte l'etagere ET une evaluation est creee,
        le tout DANS LA MEME transaction (atomique). R8 : on empeche d'archiver
        deux fois la meme bouteille."""
        if not self.est_en_stock():
            # R8 : deja archivee
            raise MaCaveError("Cette bouteille est déjà archivée.")
        # L'auteur de l'evaluation = le proprietaire de la cave de la bouteille
        auteur_id = self.conn.execute("SELECT utilisateur_id FROM cave WHERE id=?",
                                      (self.cave_id,)).fetchone()[0]
        # on cree l'objet Evaluation (ca valide la note tout de suite)
        evaluation = Evaluation(self.id, auteur_id, note, commentaire, conn=self.conn)
        sortie = date.today().isoformat()
        # UNE transaction pour les deux ecritures (bouteille + evaluation)
        with self.conn:
            # la bouteille quitte l'etagere (etagere_id = NULL) et passe archivee
            self.conn.execute(
                "UPDATE bouteille SET statut='archivee', etagere_id=NULL, date_sortie=? WHERE id=?",
                (sortie, self.id))
            # l'evaluation est inseree dans la meme transaction
            evaluation.sauvegarder()
        # on met l'objet en memoire a jour
        self.statut = "archivee"
        self.etagere_id = None
        self.date_sortie = sortie

    def retirer(self):
        """Retrait definitif : l'exemplaire est SUPPRIME de l'inventaire, mais la
        reference du vin reste au catalogue communautaire (R6). R8 : on ne retire
        pas une bouteille deja archivee."""
        if not self.est_en_stock():
            # R8
            raise MaCaveError("Une bouteille archivée ne peut pas être retirée.")
        with self.conn:
            self.conn.execute("DELETE FROM bouteille WHERE id=?", (self.id,))


# ---------------------------------------------------------------------
# Cave : passage oblige pour acceder aux donnees d'un utilisateur (R1)
# ---------------------------------------------------------------------
class Cave:
    """La cave privee d'un utilisateur. C'est le POINT D'ENTREE OBLIGE pour toucher
    ses donnees : chaque acces verifie l'appartenance (R1). C'est le coeur du
    controle d'acces cote serveur."""
    # On reutilise les colonnes de tri du Vin, en ajoutant celles propres au stock.
    COLONNES_STOCK = dict(Vin.COLONNES_TRI, prix_achat="b.prix_achat")
    # Idem pour l'historique, avec la note personnelle et la date de sortie.
    COLONNES_HISTORIQUE = dict(Vin.COLONNES_TRI, note_perso="ev.note", date_sortie="b.date_sortie")

    def __init__(self, utilisateur_id, id, conn):
        self.utilisateur_id = utilisateur_id
        self.id = id
        self.conn = conn

    # --- acces controles -----------------------------------------------
    def obtenir_etagere(self, etagere_id):
        """Recupere une etagere EN VERIFIANT qu'elle appartient a cette cave (R1).
        C'est ce controle qui bloque l'acces direct par URL aux donnees d'autrui."""
        row = self.conn.execute("SELECT * FROM etagere WHERE id=?", (lire_id(etagere_id),)).fetchone()
        if row is None:
            raise IntrouvableError("Étagère introuvable.")
        if row["cave_id"] != self.id:
            # R1 : ce n'est pas MA cave, donc interdit
            raise AccesInterditError("Cette étagère ne vous appartient pas.")
        return Etagere.depuis_ligne(row, self.conn)

    def obtenir_bouteille(self, bouteille_id):
        """Meme principe pour une bouteille : on verifie la propriete avant de la rendre (R1)."""
        row = self.conn.execute("SELECT * FROM bouteille WHERE id=?", (lire_id(bouteille_id),)).fetchone()
        if row is None:
            raise IntrouvableError("Bouteille introuvable.")
        if row["cave_id"] != self.id:
            # R1
            raise AccesInterditError("Cette bouteille ne vous appartient pas.")
        return Bouteille.depuis_ligne(row, self.conn)

    # --- etageres --------------------------------------------------------
    def etageres(self):
        """Toutes les etageres de cette cave, triees par nom."""
        rows = self.conn.execute("SELECT * FROM etagere WHERE cave_id=? ORDER BY nom COLLATE NOCASE",
                                 (self.id,)).fetchall()
        # transforme chaque ligne en objet Etagere
        return [Etagere.depuis_ligne(r, self.conn) for r in rows]

    def creer_etagere(self, nom, capacite):
        e = Etagere(nom, capacite, self.id, conn=self.conn)
        e.sauvegarder()
        return e

    def supprimer_etagere(self, etagere_id):
        # obtenir_etagere verifie d'abord la propriete (R1), puis supprimer verifie R5
        self.obtenir_etagere(etagere_id).supprimer()

    # --- bouteilles --------------------------------------------------------
    def ajouter_bouteilles(self, vin_id, etagere_id, quantite, prix_achat):
        """Ajoute plusieurs exemplaires IDENTIQUES d'un coup : tout ou rien.
        Si la capacite ne suffit pas, on refuse AVANT d'inserer quoi que ce soit,
        donc aucun ajout partiel (R3)."""
        quantite = entier_positif(quantite, "La quantité")
        prix = lire_prix(prix_achat)
        # R1 : l'etagere doit m'appartenir
        etagere = self.obtenir_etagere(etagere_id)
        vin_id = lire_id(vin_id)
        if Vin.obtenir_par_id(vin_id, self.conn) is None:
            # le vin doit exister au catalogue
            raise IntrouvableError("Ce vin n'existe pas dans le catalogue.")
        if not etagere.peut_accueillir(quantite):
            # R3 : verification de place AVANT d'inserer
            raise MaCaveError("L'étagère « " + etagere.nom + " » n'a que " +
                              str(etagere.places_libres()) + " place(s) libre(s) pour " +
                              str(quantite) + " bouteille(s) demandée(s). Rien n'a été ajouté.")
        creees = []
        # UNE SEULE transaction pour les N bouteilles
        with self.conn:
            # on cree la quantite demandee
            for i in range(quantite):
                b = Bouteille(vin_id, self.id, etagere.id, prix, conn=self.conn)
                b.sauvegarder()
                creees.append(b)
        # si une insertion plantait, la transaction annulerait tout
        return creees

    def deplacer_bouteille(self, bouteille_id, etagere_id):
        # Les deux obtenir_* verifient que bouteille ET etagere m'appartiennent (R1)
        self.obtenir_bouteille(bouteille_id).deplacer(self.obtenir_etagere(etagere_id))

    def archiver_bouteille(self, bouteille_id, note, commentaire=None):
        self.obtenir_bouteille(bouteille_id).archiver(note, commentaire)

    def retirer_bouteille(self, bouteille_id):
        self.obtenir_bouteille(bouteille_id).retirer()

    # --- consultation ----------------------------------------------------------
    def bouteilles_en_stock(self, recherche=None, type_vin=None, etagere_id=None,
                            tri="domaine", ordre="asc"):
        """Liste des bouteilles en stock : UNE LIGNE PAR EXEMPLAIRE.
        Comme chaque exemplaire a son propre prix, le tri par prix porte donc
        bien sur chaque bouteille (convention expliquee dans le README)."""
        filtre, params = filtre_recherche(recherche, type_vin)
        # cave_id=? : on ne liste que MES bouteilles (R1)
        sql = """SELECT b.id AS bouteille_id, b.prix_achat, b.date_ajout, b.etagere_id,
                        e.nom AS etagere_nom, v.id AS vin_id, v.domaine, v.nom, v.type,
                        v.millesime, v.region, """ + NOTE_MOYENNE + """ AS note_moyenne
                 FROM bouteille b JOIN vin v ON v.id = b.vin_id JOIN etagere e ON e.id = b.etagere_id
                 WHERE b.cave_id=? AND b.statut='en_stock'""" + filtre
        params = [self.id] + params
        # filtre optionnel par etagere
        if etagere_id:
            sql += " AND b.etagere_id=?"
            params.append(lire_id(etagere_id))
        sql += clause_tri(tri, ordre, self.COLONNES_STOCK, "domaine") + ", b.id"
        return self.conn.execute(sql, params).fetchall()

    def historique(self, recherche=None, type_vin=None, tri="date_sortie", ordre="desc"):
        """Bouteilles archivees de cette cave, avec MA note personnelle.
        Tri par defaut : les plus recentes d'abord ; valeurs absentes en dernier."""
        filtre, params = filtre_recherche(recherche, type_vin)
        # seulement MES bouteilles archivees (R1)
        sql = """SELECT b.id AS bouteille_id, b.prix_achat, b.date_sortie,
                        v.id AS vin_id, v.domaine, v.nom, v.type, v.millesime, v.region,
                        """ + NOTE_MOYENNE + """ AS note_moyenne,
                        ev.id AS evaluation_id, ev.note AS note_perso, ev.commentaire
                 FROM bouteille b JOIN vin v ON v.id = b.vin_id
                 JOIN evaluation ev ON ev.bouteille_id = b.id
                 WHERE b.cave_id=? AND b.statut='archivee'""" + filtre
        sql += clause_tri(tri, ordre, self.COLONNES_HISTORIQUE, "date_sortie") + ", b.id"
        return self.conn.execute(sql, [self.id] + params).fetchall()

    # --- tableau de bord --------------------------------------------------------
    def tableau_de_bord(self):
        """Calcule les indicateurs personnels affiches sur l'accueil.
        Tout est calcule a la demande par des requetes (rien n'est stocke en double)."""
        c = self.conn
        # nombre de bouteilles en stock
        nb_bouteilles = c.execute("SELECT COUNT(*) FROM bouteille WHERE cave_id=? AND statut='en_stock'",
                                  (self.id,)).fetchone()[0]
        # nombre de vins DISTINCTS (DISTINCT = sans compter les doublons)
        nb_references = c.execute(
            "SELECT COUNT(DISTINCT vin_id) FROM bouteille WHERE cave_id=? AND statut='en_stock'",
            (self.id,)).fetchone()[0]
        # somme des capacites ; COALESCE(...,0) renvoie 0 s'il n'y a aucune etagere
        capacite = c.execute("SELECT COALESCE(SUM(capacite_max),0) FROM etagere WHERE cave_id=?",
                             (self.id,)).fetchone()[0]
        # valeur du stock = somme des prix d'achat des bouteilles en stock
        valeur = c.execute(
            "SELECT COALESCE(SUM(prix_achat),0) FROM bouteille WHERE cave_id=? AND statut='en_stock'",
            (self.id,)).fetchone()[0]
        if capacite == 0:
            # aucune etagere : on evite la division par zero
            occupation = "Aucune étagère"
        else:
            # taux d'occupation global en pourcentage
            occupation = "%.0f %%" % (nb_bouteilles * 100 / capacite)
        return {"nb_bouteilles": nb_bouteilles, "nb_references": nb_references,
                "nb_etageres": len(self.etageres()), "occupation": occupation,
                "valeur_stock": valeur}


# ---------------------------------------------------------------------
# Jeu de demonstration
# ---------------------------------------------------------------------
def jeu_de_demonstration(conn):
    """Remplit la base avec des donnees d'exemple (2 utilisateurs, etageres, vins,
    exemplaires identiques et evaluations) pour la demonstration et les tests.
    Ne fait rien si le jeu est deja charge."""
    # On teste seulement l'EXISTENCE du compte alice (par son identifiant), pas son
    # mot de passe : ainsi, si la base contient deja alice, on ne tente pas de la
    # recreer (ce qui violerait la contrainte UNIQUE et ferait planter l'appli).
    deja_charge = conn.execute("SELECT 1 FROM utilisateur WHERE identifiant='alice'").fetchone()
    if deja_charge:
        return
    # Deux comptes
    alice = Utilisateur("alice", "alice@example.fr", conn=conn)
    alice.sauvegarder("alice123")
    bob = Utilisateur("bob", "bob@example.fr", conn=conn)
    bob.sauvegarder("bob123")
    # leurs caves respectives
    ca, cb = alice.cave(), bob.cave()

    # Des etageres
    salon = ca.creer_etagere("Salon", 10)
    voute = ca.creer_etagere("Cave voûtée", 20)
    cellier = cb.creer_etagere("Cellier", 12)

    # Des references de vin (catalogue partage)
    montelena = Vin("Château Montelena", "Cabernet Sauvignon", "rouge", 1967, "Californie",
                    "Cabernet californien mythique.", conn=conn).sauvegarder()
    weinbach = Vin("Domaine Weinbach", "Riesling Schlossberg", "blanc", 2019, "Alsace",
                   "Riesling sec et minéral.", conn=conn).sauvegarder()
    champagne = Vin("Billecart-Salmon", "Brut Réserve", "effervescent", 2015, "Champagne",
                    "Champagne fin et vif.", conn=conn).sauvegarder()

    # Des exemplaires (plusieurs bouteilles identiques pour une meme reference)
    # alice : 5 Montelena
    montelena_a = ca.ajouter_bouteilles(montelena, salon.id, 5, 80)
    ca.ajouter_bouteilles(weinbach, voute.id, 3, 35)
    ca.ajouter_bouteilles(champagne, voute.id, 2, 55)
    # bob : 2 Montelena (le meme vin que alice !)
    montelena_b = cb.ajouter_bouteilles(montelena, cellier.id, 2, 90)
    cb.ajouter_bouteilles(weinbach, cellier.id, 3, 32)

    # Des degustations (archivage + note) : moyenne du Montelena = (16+12+17)/3 = 15/20
    ca.archiver_bouteille(montelena_a[0].id, 16, "Puissant, tanins soyeux.")
    ca.archiver_bouteille(montelena_a[1].id, 12, "Un peu fatigué.")
    cb.archiver_bouteille(montelena_b[0].id, 17, "Magnifique.")
