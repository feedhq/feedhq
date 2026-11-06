ESLINT=node_modules/.bin/eslint
ESLINTFLAGS=

TERSER=node_modules/.bin/terser
TERSERFLAGS=

proj = feedhq
django = python $(CURDIR)/manage.py

test:
	@$(django) test --failfast --noinput

run:
	@foreman start

makemessages:
	@cd $(proj) && $(django) makemessages -a

compilemessages:
	@cd $(proj) && $(django) compilemessages

txpush:
	@tx push -s

txpull:
	@tx pull -a

coverage:
	@envdir tests/envdir coverage run `which django-admin.py` test
	@coverage html

# Asset management
# ----------------

# SASS files
scss_files = $(shell find scss -name '*.scss')

# CSS target
css = feedhq/core/static/core/css/screen.css

# Internal files that we want to lint
core_js_files = $(shell find js -name '*.js' | grep -v '\.min\.js')

# JS target (concat+minify)
bundle = feedhq/core/static/core/js/bundle.min.js

# JS source files
js_files = $(shell find vendor js -name '*.js')

lint: $(core_js_files)
	$(ESLINT) $(ESLINTFLAGS) $(core_js_files)

watch:
	watchman watch $(shell pwd)
	watchman -- trigger $(shell pwd) remake -X $(bundle) -I *.js -I *.scss -- make assets

$(bundle): $(js_files)
	@$(TERSER) $(TERSERFLAGS) \
		vendor/mousetrap.min.js \
		vendor/highlight.min.js \
		js/feedhq.js \
		> $@

$(css): $(scss_files)
	@compass compile

npm:
	@npm install

assets: npm lint $(bundle) $(css)

.PHONY: \
	test run makemessages compilemessages txpush txpull coverage lint npm
