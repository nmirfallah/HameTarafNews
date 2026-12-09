#!/usr/bin/env python3
"""Score the AI against your own hand labels.

  python eval.py make --task leanings            # write eval/labels/leanings.csv: outlets to label (column `expected`)
  python eval.py run  --task leanings            # ask the configured fast model, score it, save the run
  python eval.py run  --task leanings --model smart --note "does the big model help?"
  python eval.py run  --task groups --model claude-haiku-5-5 --prompt v1
  python eval.py history                         # every saved run, side by side
Runs cost real money (shown after each run) and are never part of the daily job.
"""
import argparse
import copy
import logging
import sys

from trendwatch import evaluation
from trendwatch.config import load_config
from trendwatch.llm import get_llm


def model_for(cfg, choice):
    """`fast` / `smart` mean the models in config.yaml; anything else is taken as a model id."""
    models = cfg["llm"]["models"]
    return models.get(choice, choice) if choice else models["fast"]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Evaluate the AI against your labels.")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--data-dir", default="data")
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make", help="create (or extend) the file of cases to label")
    mk.add_argument("--task", required=True, choices=sorted(evaluation.TASKS))
    mk.add_argument("--n", type=int, default=100, help="how many cases in total (default 100)")
    mk.add_argument("--pool", choices=("known", "cache"), default="known",
                    help="known: outlets from config.yaml and your reports (default); cache: random, mostly obscure")
    rn = sub.add_parser("run", help="score a model on your labelled cases")
    rn.add_argument("--task", required=True, choices=sorted(evaluation.TASKS))
    rn.add_argument("--model", help="fast, smart, or a model id (default: fast)")
    rn.add_argument("--prompt", default="v1")
    rn.add_argument("--note", default="")
    rn.add_argument("--mistakes", type=int, default=10, help="how many wrong answers to print")
    hs = sub.add_parser("history", help="list the saved runs")
    hs.add_argument("--task", choices=sorted(evaluation.TASKS))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    try:
        if args.cmd == "make":
            path, n = evaluation.make_candidates(args.task, args.data_dir, args.n, pool=args.pool,
                                                 cfg=load_config(args.config))
            print(f"{n} cases in {path}. Fill in the `expected` column "
                  f"({evaluation.TASKS[args.task]['help']}); leave rows you are unsure of empty: they are skipped.")
        elif args.cmd == "history":
            runs = evaluation.load_runs(task=args.task)
            print(evaluation.history_table(runs) if runs else "No runs yet: python eval.py run --task leanings")
        else:
            cfg = load_config(args.config)
            llm_cfg = copy.deepcopy(cfg["llm"])
            model = model_for(cfg, args.model)
            llm_cfg["models"] = {**llm_cfg["models"], "fast": model}
            llm_cfg["options"] = {k: v for k, v in (llm_cfg.get("options") or {}).items() if k != "batch"}
            record = evaluation.run_eval(get_llm(llm_cfg), cfg, args.task, args.prompt, model, args.note)
            print(evaluation.describe(record, args.mistakes))
    except (ValueError, FileNotFoundError, RuntimeError) as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
