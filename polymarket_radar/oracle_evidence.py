"""Read explicitly mapped UMA requests without guessing a market by title or time."""
import json
from pathlib import Path

from .uma import SUBGRAPH_URL, _post

POLYGON = {
    key: SUBGRAPH_URL.split("/subgraphs/")[0] + "/subgraphs/" + path + "/gn"
    for key, path in {
        "standard": "polygon-optimistic-oracle-v2/1.1.0",
        "managed": "polygon-managed-optimistic-oracle-v2/1.0.5",
    }.items()
}


def fetch(url, query, variables):
    result = _post(url, query, variables, 30)
    if result.get("errors") or "data" not in result:
        raise ValueError("UMA query failed: " + str(result.get("errors"))[:250])
    return result["data"]


def side(value):
    return {"0": "No", "1000000000000000000": "Yes"}.get(str(value), "Other")


def collect(mapping, read=fetch):
    actions = []
    for row in mapping:
        cid = row["condition_id"].lower()
        if row["role"] == "proposal":
            item = read(POLYGON[row["oracle"]], """
                query Proposal($id: ID!) {
                    optimisticPriceRequest(id: $id) {
                        proposalTimestamp proposer proposedPrice proposalHash
                    }
                }""", {"id": row["request_id"]})["optimisticPriceRequest"]
            if not item or item["proposalHash"].lower() != row["reference"].lower():
                raise ValueError("proposal does not match the mapped transaction")
            actions.append(dict(condition_id=cid,role="proposal",actor=item["proposer"],
                                timestamp=int(item["proposalTimestamp"]),reference=item["proposalHash"],
                                outcome=side(item["proposedPrice"])))
        elif row["role"] == "vote":
            item = read(SUBGRAPH_URL, """
                query Round($id: ID!) {
                    priceRequest(id: $id) { time resolutionTimestamp latestRound { id } }
                }""", {"id":row["request_id"]})["priceRequest"]
            if not item or not item["resolutionTimestamp"] or not item["latestRound"]:
                raise ValueError("no finalized voting round")
            cursor = ""
            while True:
                votes = read(SUBGRAPH_URL, """
                    query Reveals($round: String!, $cursor: ID!) {
                        revealedVotes(first:1000, orderBy:id, orderDirection:asc,
                                      where:{round:$round, id_gt:$cursor}) {
                            id price voter { id } numTokens
                        }
                    }""", {"round":item["latestRound"]["id"], "cursor":cursor})["revealedVotes"]
                for v in votes:
                    actions.append(dict(condition_id=cid,role="vote",actor=v["voter"]["id"],
                                        timestamp=int(item["time"]),known_at=int(item["resolutionTimestamp"]),
                                        reference=v["id"],outcome=side(v["price"]),weight=v["numTokens"]))
                if len(votes)<1000:
                    break
                if votes[-1]["id"]<=cursor:
                    raise ValueError("UMA vote pagination stalled")
                cursor=votes[-1]["id"]
        else:
            raise ValueError("unknown UMA role")
    return actions


def command(args):
    from .uma import UmaError
    data = json.loads(args.base.read_text(encoding="utf8")) if args.base else {}
    try:
        data["actions"] = collect(json.loads(args.mapping.read_text(encoding="utf8")))
    except UmaError as exc:
        raise ValueError(str(exc)) from exc
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, ensure_ascii=False),encoding="utf8")
    print(len(data["actions"]))
    return 0


def register(sub):
    p=sub.add_parser("oracle-evidence",help="按已核对的 UMA 请求映射读取提案、已公开投票")
    p.add_argument("--mapping",type=Path,required=True)
    p.add_argument("--base",type=Path)
    p.add_argument("--out",type=Path,required=True)
    p.set_defaults(func=command)
