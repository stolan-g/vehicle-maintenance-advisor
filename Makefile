.PHONY: install dev test eval lint tf-init tf-plan tf-apply build-image deploy-adk proxy

PROJECT_ID ?= $(GOOGLE_CLOUD_PROJECT)
REGION ?= us-central1
SERVICE_NAME ?= vehicle-maintenance-advisor
REPO_NAME ?= vehicle-advisor
IMAGE_URI ?= $(REGION)-docker.pkg.dev/$(PROJECT_ID)/$(REPO_NAME)/$(SERVICE_NAME):latest

install:
	python3 -m pip install --upgrade pip
	python3 -m pip install -e ".[dev]"

dev:
	adk web . --port 8000

test:
	pytest

eval:
	adk eval vehicle_advisor eval/vehicle_advisor.evalset.json --config_file_path eval/eval_config.json

lint:
	ruff check vehicle_advisor server.py tests

tf-init:
	terraform -chdir=terraform init

tf-plan:
	terraform -chdir=terraform plan -var="project_id=$(PROJECT_ID)" -var="region=$(REGION)"

tf-apply:
	terraform -chdir=terraform apply -var="project_id=$(PROJECT_ID)" -var="region=$(REGION)" -var="container_image=$(IMAGE_URI)"

build-image:
	gcloud builds submit --project="$(PROJECT_ID)" --tag="$(IMAGE_URI)" .

deploy-adk:
	adk deploy cloud_run \
		--project="$(PROJECT_ID)" \
		--region="$(REGION)" \
		--service_name="$(SERVICE_NAME)" \
		--with_ui \
		--trace_to_cloud \
		vehicle_advisor \
		-- --no-allow-unauthenticated

proxy:
	gcloud run services proxy "$(SERVICE_NAME)" --project="$(PROJECT_ID)" --region="$(REGION)" --port=8080
