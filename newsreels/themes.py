"""Story themes (ai, finance, tech, sports, politics, other). The scout labels each story; when the label is
missing or invalid, keywords decide. Themes choose the narrator voice and pace (voice.sarvam.themes)."""
from __future__ import annotations

import re

THEMES = ("ai", "finance", "tech", "sports", "politics", "other")

KEYWORDS = {
    "ai": ["ai", "artificial intelligence", "openai", "chatgpt", "gpt", "llm", "gemini", "copilot", "anthropic",
           "claude", "deepfake", "machine learning", "generative", "chatbot", "nvidia"],
    "finance": ["rbi", "inflation", "sensex", "nifty", "stock", "stocks", "shares", "market", "markets", "ipo",
                "rupee", "gdp", "economy", "economic", "bank", "banks", "repo rate", "interest rate", "tax", "gst",
                "budget", "fii", "investors", "trade deficit", "exports", "imports", "crore", "earnings", "profit",
                "valuation", "conglomerate", "fund", "loan", "emi", "fed", "bond"],
    "tech": ["tech", "technology", "smartphone", "iphone", "apple", "google", "microsoft", "samsung", "satellite",
             "isro", "spacex", "rocket", "launch", "startup", "startups", "app", "software", "chip", "chips",
             "semiconductor", "5g", "internet", "data centre", "data center", "cyber", "outage", "ev", "electric"],
    "sports": ["sports", "sport", "cricket", "ipl", "bcci", "test match", "odi", "t20", "football", "fifa", "isl", "hockey", "tennis",
               "olympic", "olympics", "kabaddi", "badminton", "wrestling", "athletics", "match", "series", "wicket",
               "century", "goal", "medal", "tournament", "world cup", "champions", "kohli", "rohit", "neeraj"],
    "politics": ["politics", "political", "election", "elections", "poll", "polls", "parliament", "lok sabha", "rajya sabha", "minister",
                 "pm modi", "modi", "bjp", "congress", "aap", "government", "cabinet", "opposition", "assembly",
                 "chief minister", "governor", "president", "supreme court", "high court", "bill", "protest",
                 "diplomatic", "summit", "sanctions", "ceasefire", "vote", "mla", "mp"],
}


def classify(text: str) -> str:
    t = " " + re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()) + " "
    scores = {k: sum(len(re.findall(rf" {re.escape(w)} ", t)) for w in ws) for k, ws in KEYWORDS.items()}
    best = max(scores, key=lambda k: scores[k])
    return best if scores[best] > 0 else "other"


def area_theme(area: str) -> str:
    """The theme an area is about, or "other" when it spans several theme groups ("politics, markets, sports,
    tech and AI"): a mixed run keeps each story's own theme."""
    t = " " + re.sub(r"[^a-z0-9 ]+", " ", (area or "").lower()) + " "
    groups = {GROUPS[k] for k, ws in KEYWORDS.items() if any(re.search(rf" {re.escape(w)} ", t) for w in ws)}
    return classify(area) if len(groups) == 1 else "other"


GROUPS = {"ai": "tech", "finance": "tech", "tech": "tech", "sports": "sports", "politics": "politics"}


def story_theme(spec: dict) -> str:
    th = str(spec.get("theme", "")).strip().lower()
    if th not in THEMES:
        th = classify(" ".join([spec.get("title", ""), spec.get("angle", ""), spec.get("query", ""),
                                " ".join(spec.get("keywords", []) or []), spec.get("area", "")]))
    # a reel made for the "AI/Tech" page keeps the tech voice and look even if the scout tagged it politics
    area = area_theme(spec.get("area", "")) if spec.get("area") else "other"
    if area != "other" and GROUPS.get(th) != GROUPS.get(area):
        return area
    return th
