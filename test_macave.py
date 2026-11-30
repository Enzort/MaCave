"""Tests des regles metier. Lancer : python -m unittest -v

But de ce fichier : verifier automatiquement que les regles de gestion (R1 a R12)
sont bien respectees, SANS lancer le serveur web ni ouvrir de navigateur.
On teste directement les classes metier (couche macave_SGBD_SQLite).

Comment ca marche :
  - unittest est le module de test integre a Python.
  - Chaque methode qui commence par "test_" est un test independant.
  - setUp() est rejoue AVANT chaque test : chaque test part donc d'une base neuve.
  - assertEqual / assertRaises / assertIsNone... verifient le resultat attendu ;
    si une verification echoue, le test est marque en echec.
"""

import os
import tempfile
import unittest

# On importe les classes metier a tester.
from macave_SGBD_SQLite import (DB, Utilisateur, Vin, MaCaveError, AccesInterditError,
                                Evaluation, jeu_de_demonstration)


class TestMaCave(unittest.TestCase):
    def setUp(self):
        """Prepare une base NEUVE avant chaque test.
        ':memory:' = base SQLite en memoire vive : rapide, et jetee a la fin du test,
        donc on ne touche jamais au vrai fichier macave.db."""
        self.conn = DB(":memory:").conn
        # deux utilisateurs de test
        self.alice = Utilisateur("alice", "alice@test.fr", conn=self.conn)
        self.alice.sauvegarder("secret123")
        self.bob = Utilisateur("bob", "bob@test.fr", conn=self.conn)
        self.bob.sauvegarder("secret123")
        # la cave d'alice, utilisee par la plupart des tests
        self.cave = self.alice.cave()
        # un vin de reference, deja au catalogue
        self.vin_id = Vin("Domaine X", "Cuvée Y", "rouge", 2015, "Bordeaux", conn=self.conn).sauvegarder()

    def test_ajout_5_bouteilles_une_seule_reference(self):
        """Ajouter 5 bouteilles identiques = 5 exemplaires mais UNE seule reference."""
        e = self.cave.creer_etagere("Salon", 10)
        self.cave.ajouter_bouteilles(self.vin_id, e.id, 5, 20)
        # l'etagere contient bien 5 bouteilles
        self.assertEqual(e.occupation(), 5)
        # mais une seule reference de vin distincte
        self.assertEqual(self.cave.tableau_de_bord()["nb_references"], 1)

    def test_depassement_de_capacite_sans_ajout_partiel(self):
        """R3 : si ca ne rentre pas, l'ajout est refuse et RIEN n'est ajoute (atomique)."""
        e = self.cave.creer_etagere("Salon", 10)
        self.cave.ajouter_bouteilles(self.vin_id, e.id, 5, 20)
        # on tente d'en ajouter 6 alors qu'il reste 5 places
        with self.assertRaises(MaCaveError):
            self.cave.ajouter_bouteilles(self.vin_id, e.id, 6, 20)
        # l'occupation n'a pas bouge : aucun ajout partiel
        self.assertEqual(e.occupation(), 5)

    def test_retrait_d_un_exemplaire(self):
        """R6 : retirer 1 bouteille sur 5 en laisse 4 ; la reference reste au catalogue."""
        e = self.cave.creer_etagere("Salon", 10)
        bouteilles = self.cave.ajouter_bouteilles(self.vin_id, e.id, 5, 20)
        self.cave.retirer_bouteille(bouteilles[0].id)
        # il reste 4 bouteilles
        self.assertEqual(e.occupation(), 4)
        # le vin existe toujours dans le catalogue
        self.assertIsNotNone(Vin.obtenir_par_id(self.vin_id, self.conn))

    def test_deplacement(self):
        """R7 : un deplacement respecte la capacite de l'etagere de destination."""
        a = self.cave.creer_etagere("A", 5)
        b = self.cave.creer_etagere("B", 1)
        bouteilles = self.cave.ajouter_bouteilles(self.vin_id, a.id, 2, 20)
        # on deplace une bouteille de A vers B
        self.cave.deplacer_bouteille(bouteilles[0].id, b.id)
        # A passe a 1, B passe a 1
        self.assertEqual((a.occupation(), b.occupation()), (1, 1))
        # B est maintenant pleine (capacite 1) : un 2e deplacement est refuse
        with self.assertRaises(MaCaveError):
            self.cave.deplacer_bouteille(bouteilles[1].id, b.id)

    def test_archivage(self):
        """Archiver une bouteille : elle quitte le stock, entre dans l'historique,
        et on ne peut plus ni la ré-archiver ni la retirer (R8)."""
        e = self.cave.creer_etagere("Salon", 10)
        bouteilles = self.cave.ajouter_bouteilles(self.vin_id, e.id, 5, 20)
        self.cave.archiver_bouteille(bouteilles[0].id, 15, "bon")
        # 4 bouteilles restent en stock
        self.assertEqual(e.occupation(), 4)
        # 1 entree dans l'historique
        self.assertEqual(len(self.cave.historique()), 1)
        # R8 : deja archivee -> on ne peut pas l'archiver une 2e fois
        with self.assertRaises(MaCaveError):
            self.cave.archiver_bouteille(bouteilles[0].id, 10)
        # R8 : ni la retirer
        with self.assertRaises(MaCaveError):
            self.cave.retirer_bouteille(bouteilles[0].id)

    def test_moyenne_communautaire(self):
        """R9/R10 : la moyenne = somme des notes / nombre de notes.
        Exemple du sujet : 16, 12 et 17 donnent 15/20."""
        vin = Vin.obtenir_par_id(self.vin_id, self.conn)
        # sans aucune note : None (et pas zero)
        self.assertIsNone(vin.note_moyenne())
        # et l'affichage correspondant est le texte non evalue
        self.assertEqual(Vin.formater_note(None), "Non évalué")
        e = self.cave.creer_etagere("Salon", 10)
        bouteilles = self.cave.ajouter_bouteilles(self.vin_id, e.id, 3, 20)
        # on archive 3 bouteilles avec les notes 16, 12, 17
        for b, note in zip(bouteilles, [16, 12, 17]):
            self.cave.archiver_bouteille(b.id, note)
        # moyenne attendue : 15
        self.assertEqual(vin.note_moyenne(), 15)

    def test_modification_note_change_la_moyenne(self):
        """Modifier une note doit changer la moyenne. R12 : seul l'auteur peut modifier."""
        e = self.cave.creer_etagere("Salon", 10)
        b = self.cave.ajouter_bouteilles(self.vin_id, e.id, 1, 20)[0]
        self.cave.archiver_bouteille(b.id, 10)
        # on recupere l'evaluation creee a l'archivage
        ev = Evaluation.obtenir_par_id(self.cave.historique()[0]["evaluation_id"], self.conn)
        # alice (l'auteur) change sa note de 10 a 18
        ev.modifier(18, "mieux", self.alice.id)
        # la moyenne suit : 18
        self.assertEqual(Vin.obtenir_par_id(self.vin_id, self.conn).note_moyenne(), 18)
        # R12 : bob n'est pas l'auteur -> interdit de modifier
        with self.assertRaises(AccesInterditError):
            ev.modifier(1, "", self.bob.id)

    def test_controle_d_acces(self):
        """R1 : bob ne peut pas acceder aux etageres ni bouteilles d'alice."""
        e = self.cave.creer_etagere("Salon", 10)
        b = self.cave.ajouter_bouteilles(self.vin_id, e.id, 1, 20)[0]
        cave_bob = self.bob.cave()
        # bob tente de lire l'etagere d'alice : refuse
        with self.assertRaises(AccesInterditError):
            cave_bob.obtenir_etagere(e.id)
        # bob tente de retirer une bouteille d'alice : refuse
        with self.assertRaises(AccesInterditError):
            cave_bob.retirer_bouteille(b.id)

    def test_donnees_invalides(self):
        """Saisies invalides : capacite 0, capacite non numerique, nom d'etagere
        en double (R2, casse ignoree), note hors 0..20."""
        with self.assertRaises(MaCaveError):
            self.cave.creer_etagere("Zéro", 0)
        with self.assertRaises(MaCaveError):
            self.cave.creer_etagere("Texte", "abc")
        e = self.cave.creer_etagere("Salon", 10)
        # R2 : "salon" est considere identique a "Salon" (casse ignoree) -> refuse
        with self.assertRaises(MaCaveError):
            self.cave.creer_etagere("salon", 5)
        b = self.cave.ajouter_bouteilles(self.vin_id, e.id, 1, 20)[0]
        # note 25 : hors de l'intervalle 0..20 -> refuse
        with self.assertRaises(MaCaveError):
            self.cave.archiver_bouteille(b.id, 25)

    def test_etagere_capacite_et_suppression(self):
        """R4 : pas de capacite sous l'occupation. R5 : pas de suppression si non vide."""
        e = self.cave.creer_etagere("Salon", 10)
        self.cave.ajouter_bouteilles(self.vin_id, e.id, 5, 20)
        # R4 : reduire a 3 alors qu'il y a 5 bouteilles -> refuse
        with self.assertRaises(MaCaveError):
            e.modifier_capacite(3)
        # R5 : supprimer une etagere non vide -> refuse
        with self.assertRaises(MaCaveError):
            e.supprimer()

    def test_pas_de_doublon_de_vin(self):
        """Anti-doublon : le meme vin avec des espaces en trop et une casse differente
        ne cree PAS une nouvelle reference, il retrouve l'id existant."""
        doublon = Vin("  domaine   x ", "CUVÉE y", "Rouge", 2015, "bordeaux", conn=self.conn)
        # sauvegarder renvoie le meme id que le vin cree dans setUp
        self.assertEqual(doublon.sauvegarder(), self.vin_id)

    def test_tableau_de_bord_sans_etagere(self):
        """Sans etagere : on affiche un etat explicite, sans division par zero."""
        self.assertEqual(self.cave.tableau_de_bord()["occupation"], "Aucune étagère")

    def test_persistance_apres_redemarrage(self):
        """Persistance : les donnees survivent a un redemarrage.
        On ecrit dans un vrai fichier, on ferme, on rouvre, et tout est toujours la."""
        dossier = tempfile.mkdtemp()
        chemin = os.path.join(dossier, "test.db")
        conn = DB(chemin).conn
        jeu_de_demonstration(conn)
        # on ferme la connexion (equivalent : on "eteint" l'application)
        conn.close()
        # on rouvre le MEME fichier : c'est le "redemarrage"
        conn2 = DB(chemin).conn
        alice = Utilisateur.authentifier("alice", "alice123", conn2)
        # alice existe toujours
        self.assertIsNotNone(alice)
        # et son stock est intact (8 bouteilles dans le jeu de demo)
        self.assertEqual(alice.cave().tableau_de_bord()["nb_bouteilles"], 8)


if __name__ == "__main__":
    # permet aussi de lancer directement : python test_macave.py
    unittest.main()
