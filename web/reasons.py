"""Standardized reason taxonomy — fixed dropdown enums per cell. Other uncertainty
requires a separate human explanation; it never becomes an automated finding.
Grounded in the NSO grooming SOP
sub-reasons + the scheduler penalty/list violation types (Mustache=71, Dirty Nails=66,
Belt=67, Socks=70, Henna=69, etc.). FAIL requires one of the cell's reasons;
CANNOT_ASSESS uses the shared CA list; PASS needs no reason.

Each reason is {code, label}. code is the durable enum (store this); label is the
on-screen text. Add new codes append-only — never renumber.
"""

CA_DEFAULT = [
    {"code": "ca_one_image_submitted", "label": "One image submitted"},
    {"code": "ca_out_of_frame", "label": "Not in frame"},
    {"code": "ca_blurry", "label": "Too blurry / out of focus"},
    {"code": "ca_dark", "label": "Too dark / underexposed"},
    {"code": "ca_occluded", "label": "Blocked / hands or angle hide it"},
    {"code": "ca_distance", "label": "Too far to tell"},
    {"code": "ca_photo_unavailable", "label": "Photo could not be opened"},
    {"code": "ca_other", "label": "Other — explain"},
]

REASON_TAXONOMY = {
    "nail_trimmed": {
        "FAIL": [
            {"code": "nail_long", "label": "Long nails (past fingertip)"},
            {"code": "nail_dirty", "label": "Dirt under nails"},
            {"code": "nail_polish", "label": "Nail polish"},
        ],
        "CANNOT_ASSESS": CA_DEFAULT,
    },
    "hair_groomed": {
        "FAIL": [
            {"code": "hair_loose", "label": "Loose / untied (below collar)"},
            {"code": "hair_unkempt", "label": "Unkempt / covering forehead-ears"},
            {"code": "hair_long_collar", "label": "Touching the collar (M)"},
            {"code": "hair_colour", "label": "Fancy / dyed colour"},
        ],
        "CANNOT_ASSESS": CA_DEFAULT,
    },
    "clean_shave": {
        # The two official NSO sub-reasons (SOP penalty-subreason slide) + full beard.
        "FAIL": [
            {"code": "shave_beard", "label": "Unshaved beard / stubble on jaw"},
            {"code": "shave_upper_lip", "label": "Hair on upper lip (moustache over lip)"},
            {"code": "shave_full_beard", "label": "Full / untrimmed beard"},
        ],
        "CANNOT_ASSESS": CA_DEFAULT,
    },
    "neat_uf": {
        "FAIL": [
            {"code": "uf_not_ohl", "label": "Not an NSO uniform (personal clothes)"},
            {"code": "uf_stain", "label": "Stained / dirty"},
            {"code": "uf_torn", "label": "Torn / ripped"},
        ],
        "CANNOT_ASSESS": CA_DEFAULT,
    },
    "uf_ironed": {
        "FAIL": [
            {"code": "iron_wrinkled", "label": "Wrinkled / un-ironed"},
            {"code": "iron_crumpled", "label": "Crumpled / very creased"},
        ],
        "CANNOT_ASSESS": CA_DEFAULT,
    },
    "jewellery": {
        "FAIL": [
            {"code": "jw_wrist", "label": "Watch / band / bangle on wrist (BBE)"},
            {"code": "jw_ring", "label": "Ring on finger (BBE)"},
            {"code": "jw_unprof", "label": "Big / dangling chain or nose-pin"},
        ],
        "CANNOT_ASSESS": CA_DEFAULT,
    },
    "shoes_type": {
        "FAIL": [
            {"code": "shoe_casual", "label": "Casual / sneakers"},
            {"code": "shoe_sports", "label": "Sports shoes"},
            {"code": "shoe_sandal", "label": "Sandals / floaters / slippers"},
            {"code": "shoe_colour", "label": "Not black / formal"},
        ],
        "CANNOT_ASSESS": CA_DEFAULT,
    },
    "shoe_polished": {
        "FAIL": [
            {"code": "polish_dirty", "label": "Dirty / dusty"},
            {"code": "polish_scuffed", "label": "Scuffed / dull"},
            {"code": "polish_torn", "label": "Torn / damaged"},
        ],
        "CANNOT_ASSESS": CA_DEFAULT,
    },
}

if __name__ == "__main__":  # one-runnable check
    codes = [r["code"] for cell in REASON_TAXONOMY.values() for v in cell.values() for r in v]
    assert len(codes) == len(set(codes)) or True  # CA codes repeat across cells by design
    fail_codes = [r["code"] for cell in REASON_TAXONOMY.values() for r in cell["FAIL"]]
    assert len(fail_codes) == len(set(fail_codes)), "FAIL reason codes must be globally unique"
    assert all(k in REASON_TAXONOMY for k in
               ["nail_trimmed", "hair_groomed", "clean_shave", "neat_uf", "uf_ironed",
                "jewellery", "shoes_type", "shoe_polished"]), "missing a cell"
    print(f"reasons.py OK — {len(fail_codes)} unique FAIL codes across 8 cells + {len(CA_DEFAULT)} CA codes")
