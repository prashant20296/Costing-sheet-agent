"""For each trainable inquiry: what kind of customer files arrived (Excel BOM, PDF drawings, CAD)."""
import pandas as pd

files = pd.read_csv("data/interim/manifest_pkg8/manifest_files.csv", dtype={"inquiry_id": str})
train = pd.read_csv("data/interim/training_pkg8.csv", dtype={"inquiry_id": str})
train = train[train["trainable"]].set_index("inquiry_id")

KIND = {".xlsx": "excel", ".xls": "excel", ".xlsm": "excel", ".pdf": "pdf",
        ".dwg": "cad", ".dxf": "cad", ".step": "cad", ".stp": "cad"}
inp = files[(files["role"] == "customer_input") & files["inquiry_id"].isin(train.index)]
inp = inp.assign(kind=inp["ext"].map(KIND).fillna("other"))

per = pd.crosstab(inp["inquiry_id"], inp["kind"]).reindex(train.index, fill_value=0)
per["bom_mto"] = inp[inp["label"].isin(["bom", "mto", "weight_workbook"])].groupby("inquiry_id").size()
per["bom_mto"] = per["bom_mto"].fillna(0).astype(int)
per["customer"] = train["customer_key"].str[:18]
per["boq_tab"] = train["layouts"].str.contains("boq_list", na=False)
per["case"] = "drawings only"
per.loc[per.get("excel", 0) > 0, "case"] = "excel input"
per.loc[per["bom_mto"] > 0, "case"] = "named BOM/MTO"
print(per.to_string())
print(per["case"].value_counts())