.PHONY: serve api test eval refresh rescore

serve:
	cd site && python3 -m http.server 8000

api:
	python3 pipeline/live.py serve

test:
	@for t in tests/test_*.py; do echo "$$t"; python3 $$t || exit 1; done
	node tests/page_logic.cjs > /dev/null && echo "page logic: ok"

eval:
	python3 pipeline/eval_chat.py

refresh:
	python3 pipeline/run_all.py

rescore:
	python3 pipeline/run_all.py --rescore
