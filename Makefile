.PHONY: install lint demo up down api payments ui contract perf quarantine report all

install:
	pip install -r requirements.txt
	python -m playwright install chromium firefox webkit

up:
	docker compose up -d --build --wait

down:
	docker compose down -v

api:
	pytest tests/api -n 4 --dist loadgroup --reruns 2 --alluredir=allure-results

payments:
	pytest tests/payments -n 4 --dist loadgroup --alluredir=allure-results

ui:
	pytest tests/ui --browser chromium --browser firefox --browser webkit -n 3 --dist loadgroup --alluredir=allure-results

contract:
	pytest tests/contract -k consumer --alluredir=allure-results
	pytest tests/contract -k provider --alluredir=allure-results

lint:
	ruff check .

demo:
	python -m tools.record_demo

perf:
	k6 run tests/perf/orders_load.js

quarantine:
	python tools/flaky_quarantine.py

report:
	allure serve allure-results

all: up api payments contract ui perf
