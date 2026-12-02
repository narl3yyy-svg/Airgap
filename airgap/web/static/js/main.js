/* Airgap Chat UI: the entry point (a native ES module, no build step).
 *
 * The UI was one 6,500-line script; it's split by topic into the modules here.
 * Each module only declares things; what used to run as the page loaded is in
 * each module's wire(), called below in exactly the original order. */
import { wire as peers } from "./peers.js";
import { wire as groups } from "./groups.js";
import { wire as pairing } from "./pairing.js";
import { wire as contacts } from "./contacts.js";
import { wire as render } from "./render.js";
import { wire as messages } from "./messages.js";
import { wire as sync } from "./sync.js";
import { wire as privacy } from "./privacy.js";
import { wire as ui } from "./ui.js";
import { wire as events } from "./events.js";
import { wire as folders } from "./folders.js";
import { wire as init } from "./init.js";

peers();
groups();
pairing();
contacts();
render();
messages();
sync();
privacy();
ui();
events();
folders();
init();
