/* MARO Community card: an entities card for one machine, in browsing order. */

const DOMAIN = "maro_community";
// Rows of entities the machine does not have, e.g. because of its firmware, are
// left out.
const ROWS = [
  ["sensor", "status"],
  ["sensor", "preheat_progress", { onlyWithValue: true }],
  ["switch", "power"],
  ["number", "cup_tray"],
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
    return ROWS.flatMap((row) => {
      if (row === "divider") return [{ type: "divider" }];
      const [domain, translationKey, { onlyWithValue } = {}] = row;
      const entity = entities.find(
        (e) =>
          e.entity_id.startsWith(`${domain}.`) &&
          e.translation_key === translationKey,
      );
      if (!entity) return [];
      const entityRow = { entity: entity.entity_id };
      if (!onlyWithValue) return [entityRow];
      return [
        {
          type: "conditional",
          conditions: ["unknown", "unavailable"].map((state) => ({
            entity: entity.entity_id,
            state_not: state,
          })),
          row: entityRow,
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
customElements.define("maro-community-card-editor", MaroCommunityCardEditor);

window.customCards = window.customCards || [];
window.customCards.push({
  type: "maro-community-card",
  name: "MARO Community",
  description:
    "Status, heating, cup tray and the roaster, coffee and brew profile selects of a MARO machine.",
});
