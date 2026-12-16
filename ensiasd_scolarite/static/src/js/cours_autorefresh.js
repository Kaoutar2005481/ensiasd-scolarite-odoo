/** @odoo-module **/
// Fiche d'un cours : tant que le résumé IA est demandé ou en cours de génération, la fiche
// vérifie toutes les 3 s l'état du résumé et se met à jour toute seule (sans recharger la page).
import { patch } from "@web/core/utils/patch";
import { FormController } from "@web/views/form/form_controller";
import { useService } from "@web/core/utils/hooks";
import { onMounted, onWillUnmount } from "@odoo/owl";

const ETATS_ATTENTE = ["demande", "en_cours"];

patch(FormController.prototype, {
    setup() {
        super.setup(...arguments);
        if (this.props.resModel !== "ensiasd.cours") {
            return;
        }
        const orm = useService("orm");
        let minuteur = null;
        let occupe = false;
        onMounted(() => {
            minuteur = setInterval(async () => {
                const racine = this.model.root;
                if (occupe || !racine || !racine.resId || racine.dirty) {
                    return;
                }
                if (!ETATS_ATTENTE.includes(racine.data.state)) {
                    return;
                }
                occupe = true;
                try {
                    const [serveur] = await orm.read("ensiasd.cours", [racine.resId], ["state", "progression"]);
                    if (serveur && (serveur.state !== racine.data.state ||
                                    (serveur.progression || "") !== (racine.data.progression || ""))) {
                        if (typeof racine.load === "function") {
                            await racine.load();
                        } else {
                            await this.model.load();
                        }
                    }
                } catch (e) {
                    console.debug("ensiasd : actualisation du résumé impossible", e);
                } finally {
                    occupe = false;
                }
            }, 3000);
        });
        onWillUnmount(() => clearInterval(minuteur));
    },
});
