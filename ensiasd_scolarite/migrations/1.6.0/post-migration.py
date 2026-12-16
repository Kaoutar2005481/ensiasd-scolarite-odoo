from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    """Nouvelle règle (25 % contrôle, 75 % examen, validation à 12) :
    recalcule les notes finales déjà enregistrées."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['ensiasd.note'].search([])._compute_final()
