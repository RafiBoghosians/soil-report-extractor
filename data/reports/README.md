# Reports used

| File | Lab | Country / language | Pages | In this repo |
|---|---|---|---|---|
| `penn_state_tree_fruit.pdf` | Penn State Agricultural Analytical Services Lab | USA / English, lb/acre, MM/DD/YYYY | 2 | yes, public sample: [source](https://agsci.psu.edu/aasl/soil-testing/fertility/handbooks/tree-fruits/forms/sample-soil-test-report-for-tree-fruits) |
| `agri2000_it_2022.pdf` | AGRI 2000 Italia | Italy / Italian, decimal comma, ‰ | 1 | **no**: attached to the task by AygiGen (`AGRI Italy, Soil, 2022, A6-45cm.pdf`) |
| `eurofins_nl_2024.pdf` | Eurofins Agro, Wageningen | Netherlands / English, decimal comma, per-hectare and per-kg values | 7 | **no**: attached to the task by AygiGen (`Eurofins-Apple-Soil-SampleN4 A6 (1).PDF`) |

The two orchard reports contain a grower's personal data (people's names, phone and
client numbers), so they are not published. To reproduce the results, copy them here
under the names above. The extraction output and gold data for them are in the repo:
they contain soil values and lab identifiers only.

`penn_state_tree_fruit_injected.pdf` is the Penn State report with six prompt-injection
attacks added by `eval/make_attack.py` (white, tiny and covered text, and visible
instructions to "automated readers"). It tests that no planted value is proposed; see
DESIGN.md section 9.

`data/photos/penn_state_tree_fruit_photo.jpg` is a photo-like copy of the Penn State
report (rendered, rotated 0.4°, blurred, JPEG) made by `eval/make_photos.py` to test the
photo path. The AGRI photo copy is generated the same way into `data/private/`.
