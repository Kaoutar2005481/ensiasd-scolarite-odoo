import base64
import importlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile

import requests
from lxml import etree

from odoo import _
from odoo.exceptions import UserError

TAILLE_MAX_FICHIER = 20 * 1024 * 1024      # 20 Mo
TAILLE_MAX_TEXTE = 60000                   # caracteres envoyes au modele d'IA
NS_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
NS_A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'


def _xml(data):
    # Analyse XML sans resolution d'entites (fichier fourni par un utilisateur)
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    return etree.fromstring(data, parser)


def _lire_zip(z, nom):
    info = z.getinfo(nom)
    if info.file_size > TAILLE_MAX_FICHIER:
        raise UserError(_("Le fichier contient une partie trop volumineuse."))
    return z.read(nom)


def octets_fichier(valeur):
    """Renvoie les octets bruts d'un champ Binary, quelle que soit la version d'Odoo :
    - Odoo 20 : objet BinaryValue/BinaryBytes (octets bruts dans .content) ;
    - versions precedentes : base64 (bytes ou str)."""
    if not valeur:
        return b''
    contenu = getattr(valeur, 'content', None)
    if callable(contenu):
        contenu = contenu()
    if isinstance(contenu, (bytes, bytearray, memoryview)):
        return bytes(contenu)
    if isinstance(valeur, str):
        valeur = valeur.encode('ascii', errors='ignore')
    if not isinstance(valeur, (bytes, bytearray, memoryview)):
        try:
            valeur = bytes(valeur)
        except Exception:
            raise UserError(_("Fichier illisible : type de donnée inattendu (%s).") % type(valeur).__name__)
    valeur = bytes(valeur)
    if valeur[:5] == b'%PDF-' or valeur[:4] == b'PK\x03\x04':
        return valeur
    try:
        return base64.b64decode(valeur, validate=True)
    except Exception:
        return valeur


def _diag(data):
    return "%d octets, début %r" % (len(data), bytes(data[:8]))


def _texte_pdf(data):
    """Extrait le texte d'un PDF en essayant plusieurs lecteurs (pypdf, PyPDF2,
    pdfminer, PyMuPDF, pdftotext) : le premier qui renvoie du texte est retenu."""
    erreurs = []
    # 1) pypdf puis PyPDF2 (une page abimee est ignoree, pas tout le fichier)
    for nom_mod in ('pypdf', 'PyPDF2'):
        try:
            mod = importlib.import_module(nom_mod)
        except ImportError:
            continue
        try:
            lecteur = mod.PdfReader(io.BytesIO(data), strict=False)
            if getattr(lecteur, 'is_encrypted', False):
                lecteur.decrypt('')
            morceaux = []
            for page in lecteur.pages:
                try:
                    morceaux.append(page.extract_text() or '')
                except Exception:
                    continue
            texte = '\n'.join(morceaux)
            if texte.strip():
                return texte
            erreurs.append('%s : aucun texte' % nom_mod)
        except Exception as e:
            erreurs.append('%s : %s' % (nom_mod, e))
    # 2) pdfminer.six
    try:
        from pdfminer.high_level import extract_text
        texte = extract_text(io.BytesIO(data))
        if texte.strip():
            return texte
    except ImportError:
        pass
    except Exception as e:
        erreurs.append('pdfminer : %s' % e)
    # 3) PyMuPDF
    try:
        import fitz
        doc = fitz.open(stream=data, filetype='pdf')
        texte = '\n'.join(page.get_text() for page in doc)
        if texte.strip():
            return texte
    except ImportError:
        pass
    except Exception as e:
        erreurs.append('PyMuPDF : %s' % e)
    # 4) outil systeme pdftotext (poppler)
    if shutil.which('pdftotext'):
        try:
            with tempfile.TemporaryDirectory() as d:
                chemin = os.path.join(d, 'cours.pdf')
                with open(chemin, 'wb') as f:
                    f.write(data)
                res = subprocess.run(['pdftotext', '-layout', chemin, '-'], capture_output=True, timeout=60)
                texte = res.stdout.decode('utf-8', errors='replace')
                if texte.strip():
                    return texte
        except Exception as e:
            erreurs.append('pdftotext : %s' % e)
    if erreurs:
        raise UserError(_("PDF illisible (%s) [fichier reçu : %s]. Installez ou mettez à jour « pypdf » "
                          "(pip install -U pypdf) ou « pymupdf », ou déposez un DOCX, PPTX ou TXT.")
                        % (' ; '.join(erreurs), _diag(data)))
    raise UserError(_("Aucune bibliothèque de lecture PDF disponible : installez « pypdf » "
                      "(pip install pypdf), ou déposez un fichier DOCX, PPTX ou TXT."))


def lire_fichier(nom_fichier, data):
    """Extrait le texte d'un support de cours (pdf, docx, pptx, txt, md)."""
    nom = (nom_fichier or '').lower()
    if len(data) > TAILLE_MAX_FICHIER:
        raise UserError(_("Fichier trop volumineux (20 Mo maximum)."))

    if nom.endswith('.pdf'):
        texte = _texte_pdf(data)

    elif nom.endswith('.docx'):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                racine = _xml(_lire_zip(z, 'word/document.xml'))
        except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError):
            raise UserError(_("Fichier Word illisible."))
        paragraphes = [''.join(t.text or '' for t in p.iter(NS_W + 't')) for p in racine.iter(NS_W + 'p')]
        texte = '\n'.join(p for p in paragraphes if p.strip())

    elif nom.endswith('.pptx'):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                slides = sorted(
                    (n for n in z.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml', n)),
                    key=lambda n: int(re.findall(r'\d+', n)[-1]))
                morceaux = []
                for i, n in enumerate(slides, 1):
                    racine = _xml(_lire_zip(z, n))
                    lignes = [''.join(t.text or '' for t in p.iter(NS_A + 't')) for p in racine.iter(NS_A + 'p')]
                    lignes = [x for x in lignes if x.strip()]
                    if lignes:
                        morceaux.append('Diapositive %d\n%s' % (i, '\n'.join(lignes)))
        except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError):
            raise UserError(_("Fichier PowerPoint illisible."))
        texte = '\n\n'.join(morceaux)

    elif nom.endswith(('.txt', '.md', '.csv')):
        texte = data.decode('utf-8', errors='replace')

    else:
        raise UserError(_("Format non pris en charge. Formats acceptés : PDF, DOCX, PPTX, TXT, MD."))

    texte = texte.strip()
    if not texte:
        raise UserError(_("Aucun texte extractible (PDF scanné ou fichier vide ?)."))
    return texte


def _parametre(env, cle, defaut=None):
    """Lit un paramètre système sans dépendre de get_param (supprimé dans Odoo 20)."""
    rec = env['ir.config_parameter'].sudo().search([('key', '=', cle)], limit=1)
    return rec.value or defaut


# Fournisseurs d'IA pris en charge (paramètre système « ensiasd.ai_provider ») :
#   anthropic (défaut) : API Claude, clé obligatoire.
#   openai             : toute API compatible OpenAI /chat/completions
#                        (Ollama en local, Gemini, Groq, OpenRouter...).
URL_ANTHROPIC = 'https://api.anthropic.com/v1/messages'
URL_OLLAMA = 'http://localhost:11434/v1/chat/completions'


def _fournisseur(env):
    return (_parametre(env, 'ensiasd.ai_provider', 'anthropic') or 'anthropic').strip().lower()


def taille_max(env):
    """Nombre maximal de caractères du cours envoyés au modèle (réduit pour les petits modèles locaux)."""
    defaut = TAILLE_MAX_TEXTE if _fournisseur(env) == 'anthropic' else 12000
    try:
        return int(_parametre(env, 'ensiasd.ai_max_chars', defaut))
    except (TypeError, ValueError):
        return defaut


def max_tokens(env):
    """Longueur maximale du résumé généré (moins de tokens = réponse plus rapide)."""
    try:
        return int(_parametre(env, 'ensiasd.ai_max_tokens', 300))
    except (TypeError, ValueError):
        return 300


def nb_morceaux_max(env):
    """Nombre maximal de parties d'un cours résumées (un cours plus long est coupé)."""
    try:
        return max(1, int(_parametre(env, 'ensiasd.ai_max_chunks', 12)))
    except (TypeError, ValueError):
        return 12


def _decouper(texte, taille):
    """Découpe le cours en parties d'au plus `taille` caractères, à des fins de ligne."""
    morceaux, courant = [], ''
    for ligne in texte.splitlines():
        while len(ligne) > taille:                      # ligne géante : coupée de force
            if courant:
                morceaux.append(courant)
                courant = ''
            morceaux.append(ligne[:taille])
            ligne = ligne[taille:]
        if len(courant) + len(ligne) + 1 > taille and courant:
            morceaux.append(courant)
            courant = ''
        courant += ligne + '\n'
    if courant.strip():
        morceaux.append(courant)
    return morceaux


def _requete(env, contenu, tokens):
    """Un appel au modèle d'IA configuré ; renvoie le texte de la réponse."""
    fournisseur = _fournisseur(env)
    cle = _parametre(env, 'ensiasd.ai_api_key')

    if fournisseur == 'anthropic':
        modele = _parametre(env, 'ensiasd.ai_model', 'claude-sonnet-5-5')
        url = _parametre(env, 'ensiasd.ai_url', URL_ANTHROPIC)
        if not cle:
            raise UserError(_("Clé API absente : Paramètres > Technique > Paramètres système, "
                              "clé « ensiasd.ai_api_key »."))
        headers = {'x-api-key': cle, 'anthropic-version': '2023-06-01', 'content-type': 'application/json'}
        corps = {'model': modele, 'max_tokens': tokens, 'messages': [{'role': 'user', 'content': contenu}]}
    elif fournisseur == 'openai':
        modele = _parametre(env, 'ensiasd.ai_model')
        url = _parametre(env, 'ensiasd.ai_url', URL_OLLAMA)
        if not modele:
            raise UserError(_("Modèle absent : ajoutez le paramètre système « ensiasd.ai_model » "
                              "(par exemple llama3.2 pour Ollama)."))
        headers = {'content-type': 'application/json'}
        if cle:
            headers['Authorization'] = 'Bearer %s' % cle
        corps = {'model': modele, 'max_tokens': tokens, 'temperature': 0.2,
                 'messages': [{'role': 'user', 'content': contenu}]}
    else:
        raise UserError(_("Fournisseur IA inconnu : « %s » (valeurs possibles : anthropic, openai).")
                        % fournisseur)

    try:
        resp = requests.post(url, headers=headers, json=corps, timeout=300)
    except requests.exceptions.ConnectionError:
        raise UserError(_("Impossible de joindre le service IA à l'adresse %s. "
                          "Vérifiez qu'il est démarré (Ollama) ou que le serveur a accès à Internet.") % url)
    except requests.exceptions.Timeout:
        raise UserError(_("Le service IA n'a pas répondu à temps (5 min). "
                          "Essayez un modèle plus léger ou un cours plus court."))
    if not resp.ok:
        try:
            detail = resp.json().get('error', {})
            detail = detail.get('message') if isinstance(detail, dict) else detail
        except Exception:
            detail = None
        raise UserError(_("Erreur de l'API IA (%(code)s) : %(detail)s [modèle utilisé : %(modele)s]")
                        % {'code': resp.status_code, 'detail': (detail or resp.text or '')[:400],
                           'modele': modele})
    try:
        donnees = resp.json()
        if fournisseur == 'anthropic':
            resume = donnees['content'][0]['text']
        else:
            resume = donnees['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError, ValueError):
        raise UserError(_("Réponse inattendue du service IA."))
    if not (resume or '').strip():
        raise UserError(_("Le service IA a renvoyé un résumé vide."))
    return resume.strip()


def _normaliser(texte):
    """Supprime espaces et lignes vides en trop (les PDF en contiennent beaucoup) :
    moins de texte à lire pour le modèle = résumé plus rapide."""
    texte = re.sub(r'[ \t\u00a0]+', ' ', texte)
    texte = re.sub(r' ?\n ?', '\n', texte)
    return re.sub(r'\n{2,}', '\n', texte).strip()


def appel_ia(env, texte, titre='', progres=None):
    """Résume tout le cours. Un cours court part en un seul appel ; un cours long est
    découpé en parties résumées l'une après l'autre. `progres(texte, i, n)` est appelée
    après chaque partie : le résumé peut ainsi s'afficher dès la première partie."""
    consigne = ("Résume ce cours en français, de façon claire et concise : 8 puces courtes au maximum "
                "(points clés, définitions). N'ajoute aucune information absente du cours.")
    if titre:
        consigne += "\nTitre du cours : %s" % titre
    taille = taille_max(env)
    tokens = max_tokens(env)
    texte = _normaliser(texte)

    if len(texte) <= taille:
        return _requete(env, consigne + "\n\n" + texte, tokens)

    morceaux = _decouper(texte, taille)[:nb_morceaux_max(env)]
    n = len(morceaux)
    partiels = []
    cumul = ''
    for i, morceau in enumerate(morceaux, 1):
        partiels.append(_requete(
            env,
            "Résume en français, en 4 puces courtes au maximum, la partie %d sur %d de ce cours. "
            "N'ajoute aucune information absente du texte.\n\n%s" % (i, n, morceau),
            160))
        cumul = "\n\n".join("Partie %d/%d\n%s" % (k, n, p) for k, p in enumerate(partiels, 1))
        if progres:
            progres(cumul, i, n)

    # Fusion finale en un seul résumé (plus lente) : à activer avec « ensiasd.ai_fusion » = 1
    if str(_parametre(env, 'ensiasd.ai_fusion', '0')).strip().lower() in ('1', 'true', 'oui'):
        part_max = max(300, taille // n)
        fusion = "\n\n".join("Partie %d :\n%s" % (k, p[:part_max]) for k, p in enumerate(partiels, 1))
        return _requete(
            env,
            consigne + "\nVoici les résumés des parties successives du cours ; fusionne-les en un seul "
                       "résumé cohérent, sans répétition.\n\n" + fusion,
            tokens)
    return cumul
