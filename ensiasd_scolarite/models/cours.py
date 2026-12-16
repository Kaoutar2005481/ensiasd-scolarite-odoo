from datetime import timedelta

from odoo import api, fields, models, _
from odoo.exceptions import UserError

from .outils_ia import _parametre, appel_ia, lire_fichier, nb_morceaux_max, octets_fichier, taille_max


# Séparation des rôles dans l'affichage (voir views/cours_views.xml) :
#   - fichier du cours, texte extrait, statut : administration et professeurs ;
#   - résumé IA : étudiants uniquement.


class Cours(models.Model):
    _name = 'ensiasd.cours'
    _inherit = ['ensiasd.verif.professeur']
    _description = 'Support de cours'
    _order = 'create_date desc'

    name = fields.Char('Titre', required=True)
    module_id = fields.Many2one('ensiasd.module', string='Module', required=True)
    filiere_id = fields.Many2one(related='module_id.filiere_id', store=True)
    prof_id = fields.Many2one('hr.employee', string='Employé professeur',
                              default=lambda self: self._default_prof())
    prof_nom = fields.Char('Professeur', related='prof_id.name', store=True)
    fichier = fields.Binary('Fichier du cours', attachment=True)
    filename = fields.Char('Nom du fichier')
    texte = fields.Text('Texte extrait', readonly=True)
    resume = fields.Text('Résumé', readonly=True)
    erreur = fields.Char('Dernière erreur', readonly=True)
    progression = fields.Char('Progression', readonly=True)
    state = fields.Selection([('brouillon', 'Sans fichier'), ('importe', 'Support disponible'),
                              ('demande', 'Résumé demandé'), ('en_cours', 'Génération en cours'),
                              ('resume', 'Résumé disponible'), ('erreur', 'Erreur')],
                             default='brouillon', readonly=True)

    @api.model
    def _default_prof(self):
        # sudo : un professeur n'a pas forcément le droit de lire hr.employee
        return self.env['hr.employee'].sudo().search([('user_id', '=', self.env.uid)], limit=1).id

    # ---------- import : le texte est extrait des qu'un fichier est depose
    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        recs._verifier_professeur()
        recs.filtered('fichier')._extraire(silencieux=True)
        recs._pregenerer()
        return recs

    def write(self, vals):
        self._verifier_professeur()
        res = super().write(vals)
        if 'module_id' in vals:
            self._verifier_professeur()
        if 'fichier' in vals:
            self._extraire(silencieux=True)
            self._pregenerer()
        return res

    def _pregenerer(self):
        # Option (paramètre système « ensiasd.ai_pregenerer » = 1) : le résumé est préparé en
        # arrière-plan dès le dépôt du cours, donc déjà prêt quand l'étudiant ouvre le cours.
        if str(_parametre(self.env, 'ensiasd.ai_pregenerer', '0')).strip().lower() not in ('1', 'true', 'oui'):
            return
        recs = self.filtered(lambda r: r.state == 'importe')
        if recs:
            recs.sudo().write({'state': 'demande', 'erreur': False})
            recs._planifier_resume()

    def _planifier_resume(self):
        # Le résumé est généré en arrière-plan : on déclenche la tâche planifiée
        # tout de suite, sans faire attendre le professeur.
        cron = self.env.ref('ensiasd_scolarite.cron_resume_ia', raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()

    @api.model
    def _cron_resumer(self):
        # Traite les résumés demandés par les étudiants (état « Résumé demandé »),
        # quelques-uns à la fois. Un cours est « réservé » (état En cours) avant l'appel
        # à l'IA, pour qu'il ne soit jamais résumé deux fois en même temps.
        limite = fields.Datetime.now() - timedelta(minutes=30)
        self.sudo().search([('state', '=', 'en_cours'), ('write_date', '<', limite)]).write(
            {'state': 'erreur', 'erreur': _("La génération a dépassé le délai : réessayez.")})
        self.env.cr.commit()
        for r in self.sudo().search([('state', '=', 'demande')], limit=5):
            r.write({'state': 'en_cours'})
            self.env.cr.commit()
            try:
                r._generer()
            except UserError as e:
                r.write({'state': 'erreur', 'erreur': e.args[0], 'progression': False})
            except Exception as e:
                self.env.cr.rollback()
                r.write({'state': 'erreur', 'erreur': _('Service IA indisponible : %s') % e, 'progression': False})
            self.env.cr.commit()

    def _extraire(self, silencieux=False):
        for r in self:
            if not r.fichier:
                r.sudo().write({'texte': False, 'resume': False, 'erreur': False, 'state': 'brouillon'})
                continue
            try:
                texte = lire_fichier(r.filename, octets_fichier(r.fichier))
            except UserError as e:
                if not silencieux:
                    raise
                r.sudo().write({'state': 'erreur', 'erreur': e.args[0]})
                continue
            r.sudo().write({'texte': texte, 'resume': False, 'erreur': False, 'state': 'importe'})

    def action_extraire(self):
        self._extraire()

    # ---------- resume : accessible aussi a l'etudiant (ecriture en sudo)
    def action_resumer(self):
        # Bouton de l'étudiant : il demande le résumé, généré en arrière-plan.
        for r in self:
            rs = r.sudo()
            if rs.state in ('demande', 'en_cours'):
                raise UserError(_("Un résumé est déjà en cours de génération pour ce cours : "
                                  "il s'affichera automatiquement."))
            if not rs.texte:
                raise UserError(_("Aucun texte à résumer : le professeur n'a pas encore déposé de fichier lisible."))
        self.sudo().write({'state': 'demande', 'erreur': False, 'progression': False})
        self._planifier_resume()
        # la fiche se recharge seule jusqu'à l'apparition du résumé (static/src/js)

    def _generer(self):
        for r in self:
            rs = r.sudo()
            if not rs.texte:
                raise UserError(_("Aucun texte à résumer : importez d'abord un fichier de cours."))

            def progres(partiel, i, n, rs=rs):
                # chaque partie terminée est enregistrée : l'étudiant la voit tout de suite
                rs.write({'resume': partiel, 'progression': '(partie %d/%d)' % (i, n)})
                self.env.cr.commit()

            try:
                resume = appel_ia(self.env, rs.texte, rs.name, progres=progres)
            except UserError:
                raise
            except Exception as e:
                rs.write({'state': 'erreur', 'erreur': _('Service IA indisponible : %s') % e, 'progression': False})
                continue
            if len(rs.texte) > taille_max(self.env) * nb_morceaux_max(self.env):
                resume += "\n\n" + _("(Note : cours très long, seules les premières parties ont été résumées.)")
            rs.write({'resume': resume, 'erreur': False, 'state': 'resume', 'progression': False})

    def action_pdf(self):
        # Bouton « Télécharger le PDF » : export du résumé du cours
        return self.env.ref('ensiasd_scolarite.action_report_cours_resume').report_action(self)
