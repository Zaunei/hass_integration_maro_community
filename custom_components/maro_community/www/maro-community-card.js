/* MARO Community card: an entities card for one machine, in browsing order. */

// The frontend replaces the custom element registry and HTMLElement while it
// starts. A card defined before that is lost: "Custom element doesn't exist".
await customElements.whenDefined("home-assistant");

const DOMAIN = "maro_community";
// Rows of entities the machine does not have, e.g. because of its firmware, are
// left out.
const ROWS = [
  ["sensor", "status", { progress: "preheat_progress" }],
  ["switch", "power"],
  ["number", "cup_tray", { type: "custom:maro-community-off-number-row" }],
  "divider",
  ["select", "roaster"],
  ["select", "coffee"],
  ["select", "profile"],
];

class MaroCommunityCard extends HTMLElement {
  setConfig(config) {
    if (!config.device_id) {
      throw new Error("Choose a device");
    }
    this._config = config;
    this._key = undefined;
    this._card = undefined;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._config) return;
    const rows = this._rows(hass);
    const key = JSON.stringify(rows);
    if (key !== this._key) {
      this._key = key;
      this._build(rows);
    }
    if (this._card) this._card.hass = hass;
  }

  _rows(hass) {
    const entities = Object.values(hass.entities || {}).filter(
      (entity) =>
        entity.device_id === this._config.device_id &&
        entity.platform === DOMAIN,
    );
    const find = (domain, translationKey) =>
      entities.find(
        (e) =>
          e.entity_id.startsWith(`${domain}.`) &&
          e.translation_key === translationKey,
      )?.entity_id;
    return ROWS.flatMap((row) => {
      if (row === "divider") return [{ type: "divider" }];
      const [domain, translationKey, { progress, type } = {}] = row;
      const entity = find(domain, translationKey);
      if (!entity) return [];
      const progressEntity = progress && find(domain, progress);
      if (!progressEntity) return [type ? { type, entity } : { entity }];
      return [
        {
          type: "custom:maro-community-progress-row",
          entity,
          progress_entity: progressEntity,
        },
      ];
    });
  }

  async _build(rows) {
    const helpers = await window.loadCardHelpers();
    const device = this._hass.devices?.[this._config.device_id];
    const card = await helpers.createCardElement({
      type: "entities",
      title: this._config.title ?? device?.name_by_user ?? device?.name,
      show_header_toggle: false,
      entities: rows,
    });
    card.hass = this._hass;
    this._card = card;
    this.replaceChildren(card);
  }

  getCardSize() {
    return this._card?.getCardSize?.() ?? 9;
  }

  static getConfigElement() {
    return document.createElement("maro-community-card-editor");
  }

  static getStubConfig(hass) {
    const entity = Object.values(hass.entities || {}).find(
      (e) => e.platform === DOMAIN,
    );
    return { device_id: entity?.device_id ?? "" };
  }
}

// A sensor row that adds the progress to the state while there is one, e.g.
// "Preheating · 64%".
class MaroCommunityProgressRow extends HTMLElement {
  setConfig(config) {
    this._config = config;
    this._row = undefined;
  }

  set hass(hass) {
    if (!this._row) {
      this._row = document.createElement("hui-generic-entity-row");
      this._row.config = this._config;
      this.style.display = "block";
      this.replaceChildren(this._row);
    }
    const entity = hass.states[this._config.entity];
    const progress = hass.states[this._config.progress_entity];
    this._row.hass = hass;
    this._row.stateObj = entity;
    this._row.textContent = [
      entity,
      ["unknown", "unavailable"].includes(progress?.state) ? null : progress,
    ]
      .filter(Boolean)
      .map((stateObj) => hass.formatEntityState(stateObj))
      .join(" · ");
  }
}

// The frontend's own number row, but it shows "Off" instead of the lowest value,
// at which the machine switches the cup tray off, and "–" while the machine does
// not tell the temperature, e.g. asleep. Only a style covers the text: the slider
// stays the original one, and if a future frontend changes the row's markup, the
// original text shows again.
class MaroCommunityOffNumberRow extends HTMLElement {
  setConfig(config) {
    this._config = config;
    this._row = undefined;
    this._text = undefined;
    this._sheet = new CSSStyleSheet();
    this.style.display = "block";
    if (this._hass) this._build();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first && this._config) this._build();
    if (this._row) this._row.hass = hass;
    this._update();
  }

  async _build() {
    const config = this._config;
    const sheet = this._sheet;
    const helpers = await window.loadCardHelpers();
    if (config !== this._config) return;
    const row = helpers.createRowElement({ entity: config.entity });
    row.hass = this._hass;
    this._row = row;
    this.replaceChildren(row);
    // The row is loaded on demand, and has a shadow root once it has rendered.
    await customElements.whenDefined(row.localName);
    await row.updateComplete;
    if (!row.shadowRoot) return;
    row.shadowRoot.adoptedStyleSheets = [
      ...row.shadowRoot.adoptedStyleSheets,
      sheet,
    ];
  }

  _update() {
    if (!this._sheet) return;
    const stateObj = this._hass.states[this._config.entity];
    const off =
      stateObj && Number(stateObj.state) === Number(stateObj.attributes.min);
    let text = "";
    if (stateObj?.state === "unknown") {
      text = "–";
    } else if (off) {
      text =
        this._hass.localize("component.switch.entity_component._.state.off") ||
        "Off";
    }
    if (text === this._text) return;
    this._text = text;
    this._sheet.replaceSync(
      text &&
        `.state { font-size: 0; }
         .state::after {
           content: ${JSON.stringify(text)};
           font-size: var(--ha-font-size-m, 14px);
         }`,
    );
  }
}

class MaroCommunityCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = config;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (this._form) this._form.hass = hass;
  }

  _render() {
    if (!this._form) {
      this._form = document.createElement("ha-form");
      this._form.computeLabel = (schema) =>
        schema.name === "device_id" ? "Device" : "Title (optional)";
      this._form.schema = [
        {
          name: "device_id",
          required: true,
          selector: { device: { integration: DOMAIN } },
        },
        { name: "title", selector: { text: {} } },
      ];
      this._form.addEventListener("value-changed", (event) => {
        this.dispatchEvent(
          new CustomEvent("config-changed", {
            detail: { config: event.detail.value },
            bubbles: true,
            composed: true,
          }),
        );
      });
      this.appendChild(this._form);
    }
    this._form.hass = this._hass;
    this._form.data = this._config;
  }
}

customElements.define("maro-community-card", MaroCommunityCard);
customElements.define("maro-community-progress-row", MaroCommunityProgressRow);
customElements.define(
  "maro-community-off-number-row",
  MaroCommunityOffNumberRow,
);
customElements.define("maro-community-card-editor", MaroCommunityCardEditor);

window.customCards = window.customCards || [];
window.customCards.push({
  type: "maro-community-card",
  name: "MARO Community",
  description:
    "Status, heating, cup tray and the roaster, coffee and brew profile selects of a MARO machine.",
});
