.PHONY: build build-docs serve update migrate migration check test clean
IYI = iyi
# .env, kept out of git, may hold GITHUB_TOKEN=… for make update.
-include .env
export GITHUB_TOKEN

# The server, the GitHub import and the migration tool.
build:
	mkdir -p bin
	$(IYI) build packs.iyi -o bin/packs --no-color
	$(IYI) build update.iyi -o bin/update --no-color
	$(IYI) build migrate.iyi -o bin/migrate --no-color
# Builds the documentation server and store tools. The first build may fetch
# the dependencies pinned in iyi.mod and iyi.sum.
build-docs:
	mkdir -p bin
	$(IYI) build docs.iyi -o bin/docs --no-color
	$(IYI) build scripts/docs_lines.iyi -o bin/docs_lines --no-color
	$(IYI) build scripts/docs_publish.iyi -o bin/docs_publish --no-color
	$(IYI) build scripts/docs_read_current.iyi -o bin/docs_read_current --no-color
# Serves the directory at http://localhost:3000 (PACKS_PORT=… for another
# port), applying pending migrations first.
serve:
	mkdir -p bin
	$(IYI) build packs.iyi -o bin/packs --no-color
	./bin/packs
# Finds the iyi modules on GitHub and writes them into data/packs.db; set
# GITHUB_TOKEN, here or in .env, for code search and a higher rate limit.
update:
	mkdir -p bin
	$(IYI) build update.iyi -o bin/update --no-color
	./bin/update
# Applies pending migrations; `make migrate ARGS=status` runs another command.
ARGS ?= up
migrate:
	mkdir -p bin
	$(IYI) build migrate.iyi -o bin/migrate --no-color
	./bin/migrate $(ARGS)
# Writes an empty migration: make migration NAME=hide_some_module
migration:
	$(MAKE) migrate ARGS="scaffold $(NAME)"
check:
	$(IYI) check packs.iyi --no-color
	$(IYI) check update.iyi --no-color
	$(IYI) check migrate.iyi --no-color
test:
	$(IYI) test
clean:
	rm -rf bin .cache/site_test.db
