"""One row per Package 8 inquiry: what we have for training."""
import re

import pandas as pd

from costing_agent.curation import excluded, load_curation

inq = pd.read_csv("data/interim/manifest_pkg8/manifest_inquiries.csv", dtype={"inquiry_id": str})
batch = pd.read_csv("data/interim/batch_pkg8/batch_summary.csv", dtype={"inquiry_id": str})
won = pd.read_csv("data/interim/won_pkg8.csv", dtype={"inquiry_id": str})
skip = excluded(load_curation())


def norm_customer(name) -> str:
    """'MICHA SOLAR MIDDLE EAST' and 'Micha Solar' -> 'MICHA SOLAR'."""
    n = re.sub(r"[^A-Z0-9& ]", " ", str(name).upper())
    n = re.sub(r"\b(MIDDLE EAST|LLC|FZE|FZCO|LIMITED|LTD)\b", " ", n)
    return re.sub(r"\s+", " ", n).strip()


t = (inq[["inquiry_id", "customer", "subject", "inv_customer_docs"]]
     .merge(batch[["inquiry_id", "layouts", "final_total", "weight_kg", "rate_per_kg"]], on="inquiry_id", how="left")
     .merge(won, on="inquiry_id", how="left"))
t["customer_key"] = t["customer"].map(norm_customer)
t["has_rfq"] = t["inv_customer_docs"].eq("Y")
t["readable"] = t["final_total"].notna()
t["excluded"] = t["inquiry_id"].isin(skip)
t["won"] = t["won"].fillna(False).astype(bool)
t["trainable"] = t["has_rfq"] & t["readable"] & ~t["excluded"]

t.to_csv("data/interim/training_pkg8.csv", index=False)
print(t[["has_rfq", "readable", "excluded", "trainable", "won"]].sum(), "\n")
print(t.groupby("customer_key").agg(inquiries=("inquiry_id", "count"), trainable=("trainable", "sum"),
      won=("won", "sum")).sort_values("trainable", ascending=False).head(10))