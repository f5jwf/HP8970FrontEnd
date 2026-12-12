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

## Memoire et incertitude NF

Dans **NF / Gain**, **Save Results** sauvegarde le balayage courant dans un fichier texte separe par tabulations, avec les frequences RF/FI/OL, le Gain, le NF et les statuts. **Load Results** ouvre ce fichier comme une trace de comparaison, sans remplacer le balayage courant. **Results memory** masque ou affiche la trace en pointilles et son onglet **Memory**. Le chemin du fichier et le choix d'affichage sont memorises.

**Uncertainty** affiche la contribution de la desadaptation entre la sortie de la source de bruit et l'entree du DUT. Entrer les deux return losses en dB positifs. Pour un produit des modules de reflexion `rho = 10^(-(RL_NS + RL_DUT)/20)`, la demi-largeur de la bande est `-20 log10(1 - rho)` dB ([Keysight AN 57-2, etape 3](https://assets-us-01.kc-usercontent.com/ecb176a6-5a2e-0000-8943-84491e5fc8d1/cc4452d0-3b26-4a3f-9ef8-d50b8a2e34d5/5952-3706E.pdf#page=32)). La bande est centree sur le NF affiche, sans modifier les mesures. Cette estimation n'inclut ni l'incertitude ENR, ni le bruit du recepteur, ni les autres desadaptations du banc. Les return losses sont constantes sur la bande.

## Calibration comparative ENR (V4.0.0)

1. Dans **ENR Loader > ENR Table**, charger puis verifier la table NS REF sur le HP8970A. Sur le HP8970B, verifier manuellement la table active, car la relecture des slots n'est pas prise en charge.
2. Dans **ENR Calibration**, copier cette table avec **Reference > Copy ENR Table as REF** ou charger son CSV. Regler le segment, la grille RF et les parametres dans **Setup**. La table REF doit couvrir les RF mesurees et la plage physique de calibration du recepteur. En Downconverter, confirmer l'OL fixe et le rejet de la frequence image.
3. Lancer **Calibrate Receiver** avec NS REF directement sur le HP8970. Reconnecter NS REF au plan d'entree du montage pour **Measure REF**, puis y placer NS DUT pour **Measure DUT**. Ne pas changer le montage ni recalibrer entre les deux. **Check REF** mesure la derive apres le DUT.
4. **Compute ENR DUT** applique `ENR_REF + (Gain_DUT - Gain_REF) + L_DUT - L_REF`. Les fichiers de pertes utilisent `Frequency;Unit;Loss_dB`. Les pertes sont interpolees en dB, sans extrapolation. Chaque segment a sa propre paire REF/DUT.
5. **Export Campaign** ecrit un CSV et son JSON associe (metadata, lectures individuelles et statut). Conserver ensemble ces deux fichiers. **Export ENR DUT** et **Send to ENR Table** acceptent tous les points valides ou une selection explicite. Le transfert ne programme pas l'appareil.

**Stop** conserve les lectures. La reprise requiert la meme session et la meme configuration. Apres redemarrage ou deconnexion, recalibrer avant toute reprise. Les mesures simulees peuvent etre archivees en campagne, pas exportees ou transferees en table ENR. Les campagnes historiques s'ouvrent en lecture seule jusqu'au choix explicite de la convention `Loss`.

Les reglages de campagne sont independants de **NF / Gain** et sauvegardes sous `enr_calibration`. Les temperatures sont enregistrees, sans pilotage de la correction a froid. Le HP8566B reste hors perimetre. La procedure V4 a ete testee en simulation et avec des doubles GPIB; elle reste a valider sur banc.

References HP-IB : [Manuel HP8970A, sections Operation et HP-IB](https://www.opweb.de/pdf/hewlett-packard--8970a--service-user--ID4960.pdf#page=134), [Manuel HP8970B](https://www.keysight.com/kr/ko/assets/9018-05289/user-manuals/9018-05289.pdf), [Manuel Prologix GPIB-Ethernet](https://prologix.biz/downloads/PrologixGpibEthernetManual.pdf).

## Tests

Incrementer `VERSION` dans `version.py` a chaque modification livree.

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
```
