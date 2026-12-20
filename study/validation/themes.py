"""Only question and event text, no resolution fields. Deterministic English rules."""
import re

def classify(text):
    s = " "+re.sub("[^a-z0-9]+"," ",text.lower())+" "
    def has(pattern):
        return bool(re.search(r"\b(?:"+pattern+r")\b",s))
    if has("nobel|most searched|searched person on google|year in search|google trends|ukraine.*(?:rare earth|minerals)|(?:minerals|rare earth).*ukraine|zachxbt|jensen huang|satoshi.*move|maduro out|russia military action against|trump.*(?:call|talk).*xi"):
        return "excluded"
    if has("presidential election|attorney general election|court election|next president of|presidential nominee|next prime minister of (?:norway|australia)"):
        return "election"
    if has("afc champion|nfc champion|lol worlds|australian open|us open winner|ballon dor|nba|wnba|mlb|nfl|nhl|epl|ucl|ufc|ncaa[a-z]*|atp|wta|fifa|uefa|la liga|f1|super bowl|world series|stanley cup|champions league|premier league|tennis|baseball|basketball|soccer|hockey|football|cricket|ipl|wimbledon|formula 1|bundesliga|liga mx|serie a|esports|dota|cs2|counter strike|valorant|league of legends|olympics|grand prix|touchdowns?|playoffs?|games? [1-9]|match winner|vs|spread|moneyline|over under"):
        return "sports"
    if has("up or down|updown|5m|15m|hourly|5 minutes?|15 minutes?"):
        return "fast"
    if has("billboard|spotify|top [0-9]+ (?:app|movie|song|album|artist)|app store|most (?:downloaded|streamed|viewed|watched|popular|followed)|number (?:one|1) (?:app|song|album|movie)|netflix|ranked|rankings?|highest grossing|leaderboard|richest (?:man|person)|best (?:ai|llm|model)|top grossing"):
        return "ranking"
    if has("drop out|complete his term|remain president|defense secretary|leave trump administration|out of power|starmer out|xi jinping out|appoint[a-z]*|resign[a-z]*|step down|fired|fire|ousted|removed from office|out as|leave office|retire[a-z]*|nominate[a-z]*|nomination for|cabinet|pick .* (?:secretary|chair|director|as)|next (?:ceo|pope|prime minister|chancellor|leader|president of|head of)|ceo|secretary of|attorney general|fed chair|leader of .* party|successor|replace[a-z]*|impeach[a-z]*|in office"):
        return "personnel"
    if has("funding lapse|recognize palestine|strait of hormuz|epstein disclosure|israeli forces|invade[a-z]*|invasion|attack[a-z]*|military|airstrikes?|strike[s]?|bomb[a-z]*|war|ceasefire|cease fire|hostages?|peace (?:deal|agreement|treaty)|arrest[a-z]*|pardon[a-z]*|sanctions?|tariffs?|executive order[s]?|sign(?:s|ed)? .* (?:bill|law|act|agreement)|pass(?:es|ed)? .* (?:bill|act|budget)|government shutdown|deport[a-z]*|supreme court|ban(?:s|ned)?|veto[a-z]*|annex[a-z]*|capture[a-z]*|take control of|nuclear|mobiliz[a-z]*|troops|meet with|visit[s]?"):
        return "government"
    if has("election|polls?|electoral|primary|democrat[a-z]*|republican[s]?|senate|congress|presidential|popular vote|presidency|governor|runoff|vote share"):
        return "election"
    if has("bitcoin|ethereum|btc|eth|solana|xrp|crypto|fdv|token|airdrop|market cap|stock price|nasdaq|s p 500"):
        return "asset"
    return "other"
