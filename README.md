# HP8970 Frontend

Application Windows Python / PySide6 pour les mesures de facteur de bruit et de gain sur HP8970A/B via Prologix GPIB-Ethernet.

## Demarrage

Double-cliquer sur `HP8970 Frontend.cmd`. Pour installer l'application dans un nouvel environnement Python 3.12 depuis PowerShell :

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Le menu **Instrument** regroupe la configuration, les tests Prologix et HP8970 et le journal. Dans **NF / Gain**, cocher **Simulation** pour utiliser Single, Auto, Stop et les exports sans materiel. Les valeurs simulees sont identifiees dans le tableau, le CSV et le PDF. Pour un essai reel, verifier la table ENR active et la calibration du recepteur. En conversion, regler l'OL externe et verifier la rejection de la frequence image avant de lancer un balayage.

Au premier lancement, l'application reprend la configuration du dossier voisin `ENR_Loader` si elle existe. Les reglages V3 sont enregistres dans `config/app_settings.json`. Les fichiers d'origine restent disponibles dans leur dossier, et les tables CSV historiques sont aussi disponibles dans `data`.

## Mesures et validation sur banc

- **Direct** utilise le mode 1.0 (`E0`). **Downconverter** utilise le mode 1.4 (`E4`), la frequence d'OL fixe (`LF`) et la bande USB (`B2`) ou LSB (`B1`). L'appareil selectionne l'ENR sous le mode choisi. L'IHM calcule la RF a partir de la FI et de l'OL. Aucune correction SSB/DSB supplementaire n'est appliquee.
- Le driver attend le signal Data Ready apres chaque declenchement et verifie la frequence FI renvoyee avec les valeurs Gain/NF (`H1`). La programmation et le retour instrument doivent etre confirmes sur le banc. Les entrees du HP8970 sont programmees a la resolution documentee de 1 MHz. En simulation, les frequences fractionnaires sont prises en charge au Hz.
- L'assistant calibre sur le balayage physique dans le mode de mesure choisi, avec la source de bruit branchee directement a l'entree du HP8970. Il selectionne la mesure non corrigee (`M1`), configure le facteur avant `CA` et attend le bit de fin de calibration dans le statut HP-IB. E20 signifie que la mesure corrigee requiert une calibration. Le statut de la calibration est a nouveau inconnu apres une deconnexion ou un redemarrage.
- En mesure, `Smoothing` fixe le nombre de lectures moyennees par le HP8970 a chaque frequence. L'assistant demande un facteur separe avant la calibration. Les deux valeurs sont memorisees. Les facteurs vont de 1 a 512 par puissances de deux. Les facteurs eleves allongent le temps de mesure.
- `Display Smoothing` applique une moyenne glissante aux courbes selon un pourcentage de la bande RF balayee. A 0 %, l'affichage utilise les valeurs brutes. Le tableau et le CSV conservent les valeurs brutes a tous les reglages.
- Sur HP8970A, `Upload & Verify` envoie la table puis compare les valeurs ENR utilisees par l'appareil aux frequences de la table. `Verify on Instrument` effectue la meme lecture sans envoyer la table. Le detail indique les valeurs attendues, lues, les ecarts et les points non lus. Cette lecture peut retourner une valeur interpolee par le HP8970. Sur HP8970B, le choix du slot est disponible et les sequences d'upload et verification restent a valider.
- **ENR Calibration** conserve les campagnes NS REF/NS DUT, les CSV historiques, la saisie des mesures et l'export ou le transfert de l'ENR DUT renseigne. La V3 retire le pilotage HP8566B et l'ancienne formule de l'interface. L'annexe reste couverte par les tests de regression de lecture et de calcul historiques.

References HP-IB : [Manuel HP8970A, sections Operation et HP-IB](https://www.opweb.de/pdf/hewlett-packard--8970a--service-user--ID4960.pdf#page=134), [Manuel HP8970B](https://www.keysight.com/kr/ko/assets/9018-05289/user-manuals/9018-05289.pdf), [Manuel Prologix GPIB-Ethernet](https://prologix.biz/downloads/PrologixGpibEthernetManual.pdf).

## Tests

Incrementer `VERSION` dans `version.py` a chaque modification livree.

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
```
