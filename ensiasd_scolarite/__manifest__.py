{
    'name': 'ENSIASD Scolarité',
    'version': '1.6.3',
    'summary': 'Gestion de la scolarité : étudiants, modules, notes, emplois du temps, contrôles, examens, résumés de cours par IA',
    'author': 'Équipe intégrateurs ENSIASD',
    'category': 'Education',
    'depends': ['base', 'mail', 'contacts', 'hr', 'calendar'],
    'data': [
        'security/security.xml',
        'security/ir.access.csv',
        'data/cron.xml',
        'reports/cours_report.xml',
        'views/scolarite_views.xml',
        'views/cours_views.xml',
        'views/menus.xml',
    ],
    'external_dependencies': {'python': ['requests']},
    'assets': {
        'web.assets_backend': ['ensiasd_scolarite/static/src/js/cours_autorefresh.js'],
    },
    'application': True,
    'installable': True,
    'license': 'LGPL-3',
}
