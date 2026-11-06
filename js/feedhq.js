/**
 * @preserve FeedHQ
 */
(function() {
	'use strict';

	var keyboard = document.getElementById('keyboard');
	var kbLoaded = null;
	var backdrop = null;

	var hideKbModal = function() {
		if (keyboard.classList.contains('hide')) {
			return;
		}
		keyboard.classList.remove('in');
		window.setTimeout(function() {
			keyboard.classList.add('hide');
		}, 300);
		if (backdrop) {
			backdrop.remove();
			backdrop = null;
		}
		if ('replaceState' in history) {
			history.replaceState(null, {}, window.location.href.split('#')[0]);
		} else {
			window.location.hash = '';
		}
	};

	var showKbModal = function() {
		if (!backdrop) {
			backdrop = document.createElement('div');
			backdrop.className = 'modal-backdrop fade in';
			backdrop.addEventListener('click', hideKbModal);
			document.body.appendChild(backdrop);
		}
		keyboard.classList.remove('hide');
		window.location.hash = 'keyboard';
		requestAnimationFrame(function() {
			keyboard.classList.add('in');
		});
		if (!kbLoaded) {
			kbLoaded = fetch(keyboard.dataset.url).then(function(response) {
				return response.text();
			}).then(function(html) {
				keyboard.innerHTML = html;
			});
		}
	};

	keyboard.addEventListener('click', function(event) {
		if (event.target.closest('[data-dismiss="modal"]')) {
			hideKbModal();
		}
	});

	var tooltip = (function() {
		var active = null;

		var destroy = function() {
			if (active) {
				active.remove();
				active = null;
			}
		};

		var show = function(el) {
			var title = el.dataset.originalTitle || '';
			if (!title) {
				return;
			}
			destroy();

			var placement = el.dataset.placement || 'top';
			var tip = document.createElement('div');
			tip.className = 'tooltip fade ' + placement + ' in';
			var arrow = document.createElement('div');
			arrow.className = 'tooltip-arrow';
			var inner = document.createElement('div');
			inner.className = 'tooltip-inner';
			inner.textContent = title;
			tip.appendChild(arrow);
			tip.appendChild(inner);
			document.body.appendChild(tip);

			var rect = el.getBoundingClientRect();
			var top = window.pageYOffset + rect.top;
			var left = window.pageXOffset + rect.left;
			var width = tip.offsetWidth;
			var height = tip.offsetHeight;
			switch (placement) {
			case 'bottom':
				top += rect.height;
				left += rect.width / 2 - width / 2;
				break;
			case 'left':
				top += rect.height / 2 - height / 2;
				left -= width;
				break;
			case 'right':
				top += rect.height / 2 - height / 2;
				left += rect.width;
				break;
			default:
				top -= height;
				left += rect.width / 2 - width / 2;
			}
			tip.style.top = top + 'px';
			tip.style.left = left + 'px';
			active = tip;
		};

		return function(el) {
			if (typeof el.dataset.originalTitle !== 'string') {
				el.dataset.originalTitle = el.getAttribute('title') || '';
				el.removeAttribute('title');
			}
			el.addEventListener('mouseenter', function() {
				show(el);
			});
			el.addEventListener('mouseleave', destroy);
		};
	})();

	var hl = function() {
		if (!document.querySelector('.feedhq-highlight')) {
			return;
		}
		hljs.initHighlightingOnLoad();
		document.querySelectorAll('pre').forEach(function(element) {
			hljs.highlightBlock(element, '\t', false);
		});
	};

	var more = function() {
		var updateIds = function() {
			var ids = Array.from(document.querySelectorAll('[data-id].new')).map(function(el) {
				return el.dataset.id;
			});
			var field = document.getElementById('id_entries');
			if (field) {
				field.value = JSON.stringify(ids);
			}
		};
		updateIds();

		var link = document.querySelector('.feedhq-more');
		if (!link) {
			return;
		}

		link.addEventListener('click', function(event) {
			event.preventDefault();
			var container = document.getElementById('entries');
			link.textContent = link.dataset.loading;
			fetch(link.href).then(function(response) {
				return response.text();
			}).then(function(fragment) {
				var include = new DOMParser().parseFromString(fragment, 'text/html').querySelector('.entries-include');
				container.appendChild(document.importNode(include, true));
				var next = include.dataset.next;
				if (next === undefined) {
					link.remove();
				} else {
					link.href = next;
					link.textContent = link.getAttribute('title');
				}
				updateIds();
			});
		});
	};

	var keys = function() {
		var view = document.body.dataset.view;

		Mousetrap.bind('?', function() {
			showKbModal();
			return false;
		});

		Mousetrap.bind('esc', function() {
			hideKbModal();
			return false;
		});

		Mousetrap.bind('up up down down left right left right b a', function() {
			window.open('http://www.youtube.com/watch?v=dQw4w9WgXcQ', '_blank');
			return false;
		});

		document.querySelectorAll('[data-mousetrap]').forEach(function(el) {
			Mousetrap.bind(el.dataset.mousetrap.split(','), function() {
				if (el.tagName === 'A') {
					el.click();
				} else if (el.tagName === 'FORM') {
					el.submit();
				}
				return false;
			});
		});

		var home = document.querySelector('#header a.home');
		Mousetrap.bind('g a', function() {
			window.location.pathname = home.dataset.all;
			return false;
		});

		Mousetrap.bind('g u', function() {
			window.location.pathname = home.dataset.unread;
			return false;
		});

		Mousetrap.bind('r', function() {
			window.location.reload();
			return false;
		});

		if (view === 'detail') {
			Mousetrap.bind('v', function() {
				window.open(document.querySelector('.date a').href, '_blank');
				return false;
			});
		}
	};

	var tables = function() {
		document.querySelectorAll('.content table').forEach(function(table) {
			var parent = table.parentElement;
			if (parent && parent.nodeName.toLowerCase() === 'div') {
				parent.classList.add('overflow');
			}
		});
	};

	var media = function() {
		if (!document.querySelector('.feedhq-media')) {
			return;
		}

		var timer;

		var setMenus = function(visible) {
			document.querySelectorAll('.feedhq-image .imgmenu').forEach(function(menu) {
				if (visible) {
					menu.style.display = 'block';
					requestAnimationFrame(function() {
						menu.classList.add('visible');
					});
				} else {
					menu.classList.remove('visible');
					window.setTimeout(function() {
						menu.style.display = 'none';
					}, 400);
				}
			});
		};

		var tap = function() {
			if (timer) {
				window.clearTimeout(timer);
			}
			setMenus(true);
			timer = window.setTimeout(function() {
				setMenus(false);
			}, 2000);
		};

		document.addEventListener('scroll', tap);
		document.addEventListener('mousemove', tap);
		document.addEventListener('imagetap', tap);
		document.addEventListener('feedhq-loaded', function() {
			tap();
			document.querySelectorAll('.feedhq-image .imgmenu a').forEach(function(item) {
				item.addEventListener('click', function(event) {
					event.preventDefault();
					if (item.classList.contains('selected')) {
						return;
					}
					item.parentElement.querySelectorAll('.selected').forEach(function(el) {
						el.classList.remove('selected');
					});
					item.classList.add('selected');
					var container = item.parentElement.parentElement;
					container.querySelectorAll('img').forEach(function(image) {
						if (item.classList.contains('zoom1')) {
							image.style.width = 'auto';
						}
						if (item.classList.contains('fit')) {
							image.style.width = '100%';
						}
						if (item.classList.contains('retina')) {
							image.style.width = parseInt(image.dataset.width, 10) / 2 + 'px';
						}
					});
				});
			});
		});

		var entryWidth = function() {
			var entry = document.getElementById('entry');
			return entry ? entry.getBoundingClientRect().width : 0;
		};

		var retina = window.devicePixelRatio >= 1.5;

		var images = Array.from(document.querySelectorAll('.content img'));
		var count = images.length;

		var onLoaded = function() {
			if (!--count) {
				document.dispatchEvent(new Event('feedhq-loaded'));
			}
		};

		images.forEach(function(image) {
			var process = function() {
				if (image.getBoundingClientRect().width <= entryWidth()) {
					onLoaded();
					return;
				}

				var menu = document.createElement('div');
				menu.className = 'imgmenu';
				var items = [
					'<a class="zoom1" href="#"><span class="text">1:1</span></a>',
					'<a class="fit selected" href="#"><span class="icon-fullscreen"></span></a>'
				];
				if (retina) {
					items.push('<a class="retina" href="#"><span class="icon-eye-open"></span></a>');
				}
				menu.innerHTML = items.join('');

				var node = image;
				var link;
				if (image.parentElement && image.parentElement.tagName === 'A') {
					node = image.parentElement;
					link = node.getAttribute('href');
				}

				var inner = document.createElement('p');
				inner.appendChild(node.cloneNode(true));

				var container = document.createElement('div');
				container.className = 'feedhq-image';
				container.appendChild(menu);
				container.appendChild(inner);

				var linkDiv;
				if (link) {
					linkDiv = document.createElement('div');
					linkDiv.className = 'feedhq-image-link';
					var extra = document.createElement('a');
					extra.setAttribute('target', '_blank');
					extra.setAttribute('rel', 'noopener');
					extra.setAttribute('href', link);
					extra.textContent = link;
					linkDiv.appendChild(extra);
					container.appendChild(linkDiv);
				}

				container.addEventListener('click', function(event) {
					var el = event.target.closest('a, img');
					if (!el || (linkDiv && el.parentElement === linkDiv)) {
						return;
					}
					event.preventDefault();
					document.dispatchEvent(new Event('imagetap'));
				});

				var clone = container.querySelector('img');
				clone.removeAttribute('width');
				clone.removeAttribute('height');
				var probe = new Image();
				probe.src = clone.getAttribute('src');
				probe.addEventListener('load', function() {
					clone.dataset.width = probe.width;
				});
				clone.style.width = '100%';

				node.replaceWith(container);
				onLoaded();
			};

			if (image.complete) {
				process();
			} else {
				image.addEventListener('load', process, { once: true });
			}
		});
	};

	window.setTimeout(function() {
		if (window.pageYOffset === 0) {
			window.scrollTo(0, 1);
		}
	}, 0);

	var touchDevice = 'ontouchstart' in document.documentElement;

	if (!touchDevice) {
		document.querySelectorAll('.tultip').forEach(tooltip);
	}

	var profile = document.querySelector('#navigation .profile');
	if (profile) {
		profile.addEventListener('click', function(event) {
			event.preventDefault();
		});
	}

	hl();
	media();
	tables();
	keys();
	more();

	window.FeedHQ = {
		tooltip: tooltip
	};
})();
