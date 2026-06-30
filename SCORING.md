# SCH-Score: Software Supply Chain Hygiene Score

## Formula

```
SCH = 0.35 × norm_scorecard
    + 0.30 × (1 − norm_vuln_density)
    + 0.20 × sbom_completeness_ratio
    + 0.15 × provenance_present
```

## Component Definitions

### `norm_scorecard` (Weight: 0.35)
- **Source**: OpenSSF Scorecard `aggregate_score` (0–10 scale)
- **Normalization**: Min-max normalized across the full combined dataset (Group A + Group B)
- **Rationale**: Scorecard is the most comprehensive single signal of project security posture, covering 18 individual checks including branch protection, code review, CI/CD, dependency pinning, and vulnerability management.

### `1 − norm_vuln_density` (Weight: 0.30)
- **Source**: `vuln_density = total_unique_cve_count / component_count` from OSV.dev
- **Normalization**: Min-max normalized across full dataset, then inverted (1 − value) so lower vulnerability density yields a higher score
- **Rationale**: Direct measurement of known-vulnerability exposure per dependency. Inverted because fewer vulnerabilities = better hygiene.

### `sbom_completeness_ratio` (Weight: 0.20)
- **Source**: Syft CycloneDX SBOM generation
- **Formula**: `1 − (unresolved_component_count / component_count)`
- **Edge case**: If `component_count == 0`, defaults to `0.0`
- **Rationale**: An SBOM with many unresolved (versionless) components is less useful for vulnerability scanning and audit. Higher completeness indicates better dependency declaration practices.

### `provenance_present` (Weight: 0.15)
- **Source**: SLSA Verifier check of release artifacts
- **Value**: `1.0` if `slsa_verifier_result == "pass"`, else `0.0`
- **Rationale**: Binary signal of whether the project ships cryptographically verified build provenance. This is the most aspirational metric — few projects achieve it today — hence the lowest weight.

## Weight Rationale

| Component | Weight | Justification |
|-----------|--------|---------------|
| Scorecard | 0.35 | Broadest coverage of security practices (18 checks). Most established metric. |
| Vuln Density | 0.30 | Most direct measure of downstream risk to consumers. |
| SBOM Completeness | 0.20 | Prerequisite for vulnerability scanning effectiveness. |
| Provenance | 0.15 | Important but nascent; binary and low adoption means less discriminatory power. |

Weights sum to 1.00. The choice is informed by prior work on software supply chain maturity models (SLSA, S2C2F, OSSF frameworks) but remains a subjective design decision documented here for transparency and reproducibility.

## Score Range

- **Minimum**: 0.0 (worst hygiene — low scorecard, high vuln density, no SBOM completeness, no provenance)
- **Maximum**: 1.0 (perfect hygiene)
- **Expected distribution**: Right-skewed; most packages will cluster in 0.2–0.6 range based on prior studies of open-source ecosystems.

## Edge Cases

1. **Missing Scorecard**: If scorecard failed for a package, `aggregate_score` is treated as `NaN` → filled with 0 before normalization.
2. **No SBOM components**: `sbom_completeness_ratio = 0.0`.
3. **No release**: `provenance_present = 0.0` (cannot have provenance without a release).
4. **All packages identical on a metric**: Min-max normalization returns 0.5 for all (avoids division by zero).
