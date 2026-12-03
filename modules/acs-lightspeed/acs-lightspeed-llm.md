# OpenShift Lightspeed LLM credentials (EnMaaS)

Feature: ACS Lightspeed risk AI  
Module: `acs-lightspeed`  
PM: -

This is the **source of truth** for which LLM this module uses and how to get a lab API token. Do not duplicate these steps in `--help` or other docs - link here instead.

## Default for this toolkit

| Field | Default |
|-------|---------|
| OLS provider type | `openai` (OpenAI-compatible API) |
| API URL | `https://api.enmaas.devshift.net/v1` |
| Model | `rits/zai-org/glm-5-3` (GLM 5.3 via EnMaaS; free tier) |
| API token | **you** paste under Integration Secrets (never in git) |

Committed non-secret defaults: [`config/acs-lightspeed.defaults.json`](../../config/acs-lightspeed.defaults.json).

**EnMaaS** (Engineering Model-as-a-Service) is Red Hat’s internal model gateway. Free open-weight models (including GLM 5.3) are available at zero token cost; paid frontier models on the same key count against your AI budget. See [EnMaaS on The Source](https://source.redhat.com/departments/products_and_global_engineering/workload_management/enmaas) and the [EnMaaS FAQ](https://docs.google.com/document/d/18EmlKT5ooP-6TG3KbQNnpPt9HplIJiGME4q-CwnxcIc/edit).

## Provision an EnMaaS API key

1. Connect to the **corporate VPN**.
2. Open Atlas EnMaaS key management: [https://devservices.dpp.openshift.com/support/enmaas](https://devservices.dpp.openshift.com/support/enmaas).
3. Generate (or regenerate) a personal API key. Keys are **individual** today; service accounts are not available yet (see EnMaaS FAQ).
4. In this tool: **Lab credentials → Integration Secrets → OpenShift Lightspeed LLM**.
5. Confirm provider `openai`, URL `https://api.enmaas.devshift.net/v1`, model `rits/zai-org/glm-5-3` (or leave fields blank so defaults apply).
6. Paste the key into **API token** and **Save**. Leave the token blank on later Saves to keep the stored secret.
7. Run `acs-lightspeed` (`--run`).

If a past key stopped working after a platform rotation, regenerate in Atlas and Save again. Support: Slack `#forum-enmaas`.

## Lab checks before `--run`

- RHACS 5.0+ Central on OpenShift (same cluster that will host OLS).
- Central OpenShift credentials work in this tool (`oc` via lab login).
- EnMaaS token saved as above.
- Cluster egress can reach `api.enmaas.devshift.net` (OLS calls the LLM from inside the cluster).

## Overrides

You may point Integration Secrets at another OpenAI-compatible endpoint (or a different EnMaaS model id) for a single lab. That is an override, not a change to the toolkit default. Product OLS also supports other provider types (Azure OpenAI, watsonx, RHOAI, …); this module’s v1 path is OpenAI-compatible only.

## Related

- Talk track after install: [`acs-lightspeed-demo.md`](/help?doc=acs-lightspeed-demo)
- Module CLI: `./modules/acs-lightspeed/acs-lightspeed.sh --help`
