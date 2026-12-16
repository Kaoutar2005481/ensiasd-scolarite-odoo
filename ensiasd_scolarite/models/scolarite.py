from datetime import datetime, timedelta

import pytz

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class Filiere(models.Model):
    _name = 'ensiasd.filiere'
    _description = 'Filière'

    code = fields.Char(required=True)
    name = fields.Char('Nom', required=True)
    module_ids = fields.One2many('ensiasd.module', 'filiere_id', string='Modules')
    etudiant_ids = fields.One2many('ensiasd.etudiant', 'filiere_id', string='Étudiants')

    @api.constrains('code')
    def _check_code(self):
        for r in self:
            if self.search_count([('code', '=', r.code), ('id', '!=', r.id)]):
                raise ValidationError(_('Le code de filière doit être unique.'))


class Module(models.Model):
    _name = 'ensiasd.module'
    _description = 'Module'

    code = fields.Char(required=True)
    name = fields.Char('Intitulé', required=True)
    filiere_id = fields.Many2one('ensiasd.filiere', string='Filière', required=True)
    semestre = fields.Selection([(f'S{i}', f'S{i}') for i in range(1, 11)], default='S5')
    volume_horaire = fields.Integer('Volume horaire (h)')
    coefficient = fields.Float(default=1.0)
    prof_ids = fields.Many2many('hr.employee', string='Professeurs')
    # Comptes utilisateurs des professeurs : sert aux règles d'accès (un professeur n'a pas le
    # droit de lire les fiches employés complètes, on ne peut donc pas passer par hr.employee).
    prof_user_ids = fields.Many2many('res.users', 'ensiasd_module_prof_user_rel', 'module_id', 'user_id',
                                     string='Comptes professeurs', compute='_compute_prof_user_ids',
                                     store=True)

    @api.depends('prof_ids', 'prof_ids.user_id')
    def _compute_prof_user_ids(self):
        for r in self:
            r.prof_user_ids = r.sudo().prof_ids.user_id

    @api.depends('code', 'name', 'filiere_id.code')
    def _compute_display_name(self):
        for r in self:
            r.display_name = f"[{r.filiere_id.code or ''}-{r.code or ''}] {r.name or ''}"


class Etudiant(models.Model):
    _name = 'ensiasd.etudiant'
    _description = 'Étudiant'
    _inherit = ['mail.thread']

    name = fields.Char('Nom complet', compute='_compute_name', store=True)
    nom = fields.Char(required=True)
    prenom = fields.Char('Prénom', required=True)
    cne = fields.Char('CNE', required=True)
    date_naissance = fields.Date('Date de naissance')
    email = fields.Char()
    phone = fields.Char('Téléphone')
    filiere_id = fields.Many2one('ensiasd.filiere', string='Filière', required=True)
    user_id = fields.Many2one('res.users', string='Compte utilisateur')
    partner_id = fields.Many2one('res.partner', string='Contact', readonly=True, copy=False)
    note_ids = fields.One2many('ensiasd.note', 'etudiant_id', string='Notes')
    active = fields.Boolean(default=True)

    @api.model_create_multi
    def create(self, vals_list):
        # Chaque étudiant est aussi enregistré dans le module Contacts (res.partner)
        for vals in vals_list:
            if not vals.get('partner_id'):
                nom = f"{(vals.get('nom') or '').upper()} {vals.get('prenom') or ''}".strip()
                vals['partner_id'] = self.env['res.partner'].sudo().create({
                    'name': nom or 'Étudiant',
                    'email': vals.get('email') or False,
                    'phone': vals.get('phone') or False,
                }).id
        return super().create(vals_list)

    @api.depends('nom', 'prenom')
    def _compute_name(self):
        for r in self:
            r.name = f"{(r.nom or '').upper()} {r.prenom or ''}".strip()

    @api.constrains('cne')
    def _check_cne(self):
        for r in self:
            if self.with_context(active_test=False).search_count([('cne', '=', r.cne), ('id', '!=', r.id)]):
                raise ValidationError(_('Le CNE %s existe déjà.') % r.cne)


class Seance(models.Model):
    _name = 'ensiasd.seance'
    _description = "Séance d'enseignement"

    jour = fields.Selection([('Lundi', 'Lundi'), ('Mardi', 'Mardi'), ('Mercredi', 'Mercredi'),
                             ('Jeudi', 'Jeudi'), ('Vendredi', 'Vendredi'), ('Samedi', 'Samedi')], required=True)
    heure_debut = fields.Float('Début', required=True)
    heure_fin = fields.Float('Fin', required=True)
    module_id = fields.Many2one('ensiasd.module', required=True)
    filiere_id = fields.Many2one(related='module_id.filiere_id', store=True)
    type = fields.Selection([('CM', 'Cours'), ('TD', 'TD'), ('TP', 'TP')], default='CM')
    groupe = fields.Char()
    prof_id = fields.Many2one('hr.employee', string='Professeur')
    salle = fields.Char()

    @api.constrains('heure_debut', 'heure_fin')
    def _check_heures(self):
        for r in self:
            if r.heure_fin <= r.heure_debut:
                raise ValidationError(_("L'heure de fin doit être après l'heure de début."))


class Evaluation(models.Model):
    _name = 'ensiasd.evaluation'
    _description = 'Contrôle / Examen'

    type = fields.Selection([('controle', 'Contrôle'), ('examen', 'Examen')], required=True, default='controle')
    libelle = fields.Char('Libellé')
    module_id = fields.Many2one('ensiasd.module', required=True)
    filiere_id = fields.Many2one(related='module_id.filiere_id', store=True)
    date = fields.Date(required=True)
    heure_debut = fields.Float('Début')
    heure_fin = fields.Float('Fin')
    salle = fields.Char()
    surveillant_ids = fields.Many2many('hr.employee', string='Surveillants')
    event_id = fields.Many2one('calendar.event', string='Événement calendrier', readonly=True)

    def _valeurs_evenement(self):
        self.ensure_one()
        tz = pytz.timezone(self.env.user.tz or 'Africa/Casablanca')

        def _utc(naif):
            # Odoo stocke les dates en UTC : on convertit l'heure locale saisie
            return tz.localize(naif).astimezone(pytz.utc).replace(tzinfo=None)

        base = datetime.combine(self.date, datetime.min.time())
        # invités : professeurs surveillants + professeurs du module
        profs = (self.surveillant_ids | self.module_id.prof_ids).sudo()
        return {
            'name': f"{dict(self._fields['type'].selection)[self.type]} - {self.module_id.name}",
            'start': _utc(base + timedelta(hours=self.heure_debut)),
            'stop': _utc(base + timedelta(hours=self.heure_fin or self.heure_debut + 1)),
            'location': self.salle or '',
            'partner_ids': [(6, 0, profs.work_contact_id.ids)],
        }

    def _sync_evenement(self):
        """Crée ou met à jour l'événement du calendrier : il apparaît dans le calendrier
        des professeurs surveillants et des professeurs du module."""
        for r in self:
            if not r.date:
                continue
            valeurs = r._valeurs_evenement()
            if r.event_id:
                r.event_id.sudo().write(valeurs)
            else:
                r.sudo().event_id = self.env['calendar.event'].sudo().create(valeurs)

    def action_creer_evenement(self):
        self._sync_evenement()

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        recs._sync_evenement()
        return recs

    def write(self, vals):
        res = super().write(vals)
        if {'date', 'heure_debut', 'heure_fin', 'salle', 'surveillant_ids', 'module_id', 'type'} & set(vals):
            self._sync_evenement()
        return res

    def unlink(self):
        evenements = self.event_id.sudo()
        res = super().unlink()
        evenements.unlink()
        return res


class VerifProfesseur(models.AbstractModel):
    """Vérifie qu'un professeur n'agit que sur les modules qui lui sont affectés.
    Un module sans professeur affecté reste ouvert à tous les professeurs.
    L'administration n'est jamais restreinte. Cette vérification est faite ici (et non par une
    règle d'accès à domaine) pour rester fiable et renvoyer un message clair."""
    _name = 'ensiasd.verif.professeur'
    _description = 'Contrôle professeur / module'

    def _verifier_professeur(self):
        user = self.env.user
        if (self.env.su or user.has_group('ensiasd_scolarite.group_admin_scolarite')
                or user.has_group('base.group_system')):
            return
        for r in self:
            profs = r.module_id.sudo().prof_ids.user_id
            if profs and user not in profs:
                raise ValidationError(_(
                    "Vous n'êtes pas affecté au module « %s » : seuls ses professeurs peuvent "
                    "y déposer un cours ou saisir des notes.") % r.module_id.sudo().name)


class Note(models.Model):
    _name = 'ensiasd.note'
    _inherit = ['ensiasd.verif.professeur']
    _description = 'Note'

    etudiant_id = fields.Many2one('ensiasd.etudiant', required=True, ondelete='cascade')
    module_id = fields.Many2one('ensiasd.module', required=True)
    note_controle = fields.Float('Note contrôle')
    note_examen = fields.Float('Note examen')
    note_finale = fields.Float('Note finale', compute='_compute_final', store=True)
    resultat = fields.Selection([('valide', 'Validé'), ('non_valide', 'Non validé')],
                                compute='_compute_final', store=True)

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        recs._verifier_professeur()
        return recs

    def write(self, vals):
        self._verifier_professeur()
        res = super().write(vals)
        if 'module_id' in vals:
            self._verifier_professeur()
        return res

    # Règles de calcul : 25 % contrôle + 75 % examen ; module validé à partir de 12/20
    POIDS_CONTROLE = 0.25
    POIDS_EXAMEN = 0.75
    SEUIL_VALIDATION = 12.0

    @api.depends('note_controle', 'note_examen')
    def _compute_final(self):
        for r in self:
            r.note_finale = round(self.POIDS_CONTROLE * r.note_controle
                                  + self.POIDS_EXAMEN * r.note_examen, 2)
            r.resultat = 'valide' if r.note_finale >= self.SEUIL_VALIDATION else 'non_valide'

    @api.constrains('etudiant_id', 'module_id')
    def _check_unique_note(self):
        for r in self:
            if self.search_count([('etudiant_id', '=', r.etudiant_id.id),
                                  ('module_id', '=', r.module_id.id), ('id', '!=', r.id)]):
                raise ValidationError(_("Une note existe déjà pour cet étudiant dans ce module."))

    @api.constrains('note_controle', 'note_examen')
    def _check_notes(self):
        for r in self:
            if not (0 <= r.note_controle <= 20 and 0 <= r.note_examen <= 20):
                raise ValidationError(_('Les notes doivent être comprises entre 0 et 20.'))
