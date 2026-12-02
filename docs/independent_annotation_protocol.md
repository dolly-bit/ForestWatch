# ForestWatch independent annotation protocol

## Target being annotated

The binary verdict is specifically **natural vegetation loss**, not any land-cover change.

- `y`: clear evidence that natural vegetation was removed or substantially degraded between the supplied before/after observation periods.
- `n`: no clear evidence of natural vegetation loss. This includes seasonal crop cycles, harvest, temporary bare fields, construction on previously non-vegetated land, and no visible change.
- `?`: evidence is insufficient, dates are unsuitable, the location is ambiguous, or the change cannot be classified confidently.

Do not use the detector's NDVI score, sampling stratum, component status, or any previous review verdict to decide the label.

## Change type

Choose one primary value:

- `natural_vegetation_loss`
- `crop_cycle_or_field_change`
- `construction_or_road`
- `mining_or_quarry`
- `other_bare_ground`
- `no_visible_change`
- `cannot_tell`

The change type describes the observed land-cover transition. It does not automatically determine the binary verdict. For example, construction/road is `n` for the natural-vegetation-loss target unless the evidence shows that natural vegetation was cleared for it.

## Land-cover class

Record the apparent pre-change land cover where possible: `tree_cover`, `shrubland`, `grassland`, `cropland`, `built_up`, `bare_sparse`, `water`, or `unknown`.

## Evidence rules

1. Compare imagery from the before and after periods. Check acquisition dates; a current basemap alone is not evidence of what changed during the study interval.
2. Inspect the original dated satellite imagery in GIS. The supplied false-colour chip (SWIR2/NIR/red) is a location-specific preview only, not a substitute for the full source imagery.
3. Distinguish persistent conversion or removal of natural vegetation from seasonal crop/grass phenology, harvest, drought, shadows, cloud contamination, and temporary soil exposure.
4. If the location is cropland, do not label crop-cycle changes as natural vegetation loss.
5. Do not infer a change solely from a large NDVI decrease or from the detector's selected location.
6. Use `?` when dates, imagery quality, or land-cover context do not support a defensible decision. Do not force a binary answer.

## Confidence and evidence fields

- `confidence`: `high`, `medium`, or `low`.
- `evidence_source`: identify the imagery/provider or other source actually inspected.
- `evidence_date`: acquisition date(s) of the evidence inspected, not the date the annotation was entered.
- `notes`: briefly explain the visible transition and any ambiguity.

## Blinding and data handling

- The independent reviewer receives `independent_review_blind.csv` and its linked NDVI quicklooks only.
- Do not share `independent_review_master.csv`, which contains sampling strata and NDVI-drop values.
- Do not reveal the earlier 60-candidate verdicts or the exploratory threshold/ROC-AUC results before the independent review is complete.
- Preserve the completed blind sheet unchanged. Store any adjudicated labels in a separate file with reviewer identity and adjudication provenance.

## Interpretation

The sample is spatially thinned and stratified from one prediction run. Detected components and random valid non-detection pixels are different sampling units. Non-detections are not confirmed negatives. Report the sampling design and any shortfall; do not describe the resulting sample as a probability sample of the whole Aravalli region unless inclusion probabilities and the sampling frame justify that claim.
