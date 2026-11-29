import sqlite3
from flask import Response, jsonify, request, send_file, stream_with_context

from .ai_jobs import IPTVReviewEvidence
from .ai_routes import local_json
from .iptv_provider_manager import IPTVProviderManager
from .iptv_movie_store import IPTVSelectionError

from .iptv_tmdb import IPTVTMDBClient, IPTVTMDBError
from .iptv_xtream import XtreamError
from .iptv_service import IPTVSeekUnavailable
from .tmdb_people import normalize_tmdb_person_details


def _iter_upstream_chunks(upstream, chunk_size=64 * 1024, on_complete=None):
    reader = getattr(upstream, "read1", None) or upstream.read
    received = 0
    try:
        while True:
            chunk = reader(chunk_size)
            if not chunk:
                if on_complete:
                    on_complete(received)
                break
            received += len(chunk)
            yield chunk
    finally:
        upstream.close()


def register_iptv_routes(app, manager_provider, *, ai_provider=lambda: 'ollama', data_root_provider=None,
                         review_account=None, review_jobs=None):
    def current_manager():
        return manager_provider() if callable(manager_provider) else manager_provider

    def service(provider_id):
        return current_manager().service(provider_id)

    def movie_service(provider_id):
        return current_manager().movie_service(provider_id)

    def read_data_root():
        if data_root_provider is not None:
            return data_root_provider()
        return current_manager().root.parent

    def evidence_reader(provider_id):
        return IPTVReviewEvidence(provider_id, review_account, review_jobs) if review_account and review_jobs else None

    def authorize_review(revision):
        if isinstance(revision, dict) and revision.get('account_id'):
            if not review_account or revision['account_id'] != review_account():
                raise IPTVSelectionError('iptv_review_changed', 'The account changed. Refresh the review list.')

    def valid_movie_id(value):
        return type(value) is int and 0 < value <= 2147483647

    @app.post("/api/iptv/movies/availability")
    def iptv_movie_availability():
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or set(body) != {"tmdb_ids"}:
            return jsonify({"error": "tmdb_ids is required"}), 400
        ids = body["tmdb_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= 100 or not all(map(valid_movie_id, ids)):
            return jsonify({"error": "Supply 1 to 100 positive integer movie IDs"}), 400
        try:
            return jsonify(IPTVProviderManager.movie_availability(read_data_root(), list(dict.fromkeys(ids))))
        except (OSError, RuntimeError, ValueError):
            return jsonify({"error": "Saved IPTV provider registry is unavailable"}), 503

    @app.post("/api/iptv/movies/sources")
    def iptv_movie_available_sources():
        body = request.get_json(silent=True)
        if (not isinstance(body, dict) or set(body) != {"provider_id", "tmdb_id"}
                or not isinstance(body["provider_id"], str) or not valid_movie_id(body["tmdb_id"])):
            return jsonify({"error": "A provider ID and positive integer movie ID are required"}), 400
        try:
            return jsonify(IPTVProviderManager.movie_sources(read_data_root(), body["provider_id"], body["tmdb_id"]))
        except KeyError:
            return jsonify({"error": "IPTV provider was not found"}), 404
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            return jsonify({"error": "Saved IPTV movie catalog is unavailable"}), 503

    @app.get("/api/iptv/providers/<provider_id>/people/<int:person_id>")
    def iptv_person(provider_id, person_id):
        try:
            manager = current_manager()
            manager._record(provider_id)
            if not 0 < person_id <= 2147483647:
                raise ValueError("A valid person ID is required")
            raw = IPTVTMDBClient(manager.metadata_settings).person(person_id)
            return jsonify(normalize_tmdb_person_details(raw))
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    def error_response(error, provider_id="", status=400):
        if isinstance(error, KeyError):
            status = 404
        elif getattr(error, 'code', None) == 'iptv_review_changed':
            status = 409
        message = current_manager().redacted_error(error, provider_id).strip("'")
        return jsonify({"error": message}), status

    @app.get("/api/iptv/providers")
    def iptv_providers():
        try:
            return jsonify(current_manager().list_providers())
        except RuntimeError as error:
            return error_response(error, status=500)

    @app.route("/api/iptv/metadata/settings", methods=["GET", "PATCH"])
    def iptv_metadata_settings():
        manager = current_manager()
        try:
            if request.method == "GET":
                return jsonify(manager.metadata_settings.public())
            data = request.get_json(silent=True) or {}
            if "ollama" in data:
                ollama = data.get("ollama") if isinstance(data.get("ollama"), dict) else {}
                return jsonify(manager.metadata_settings.save_ollama(
                    enabled=bool(ollama.get("enabled")),
                    url=ollama.get("url", ""),
                    model=ollama.get("model", ""),
                ))
            return jsonify(manager.metadata_settings.save(
                data.get("credential", ""),
                data.get("credential_type"),
                clear=bool(data.get("clear")),
            ))
        except (ValueError, RuntimeError) as error:
            return error_response(error)

    @app.post("/api/iptv/metadata/test")
    def iptv_metadata_test():
        manager = current_manager()
        try:
            configured = IPTVTMDBClient(manager.metadata_settings).validate()
            return jsonify({"tmdb_configured": bool(configured), "valid": bool(configured)})
        except (ValueError, RuntimeError, IPTVTMDBError) as error:
            return error_response(error)

    @app.post("/api/iptv/providers")
    def iptv_provider_create():
        data = request.get_json(silent=True) or {}
        try:
            provider = current_manager().create_provider(
                data.get("name"),
                data.get("server_url"),
                data.get("username"),
                data.get("password"),
                data.get("allow_insecure_tls", False),
            )
            return jsonify(provider), 201
        except (ValueError, RuntimeError) as error:
            return error_response(error)

    @app.route("/api/iptv/providers/<provider_id>", methods=["GET", "PATCH", "DELETE"])
    def iptv_provider_detail(provider_id):
        manager = current_manager()
        try:
            if request.method == "GET":
                return jsonify(manager.get_provider(provider_id))
            data = request.get_json(silent=True) or {}
            if request.method == "DELETE":
                return jsonify(manager.remove_provider(provider_id, data.get("confirm_name")))
            return jsonify(manager.update_provider(
                provider_id,
                name=data.get("name"),
                server_url=data.get("server_url"),
                username=data.get("username"),
                password=data.get("password"),
                allow_insecure_tls=data.get("allow_insecure_tls"),
            ))
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.route("/api/iptv/providers/selection", methods=["GET", "POST"])
    def iptv_provider_selection():
        data = request.get_json(silent=True) or {}
        try:
            if request.method == "GET":
                return jsonify(provider=current_manager().selected_provider())
            return jsonify(current_manager().set_selection(data.get("provider_id")))
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, str(data.get("provider_id") or ""))

    @app.post("/api/iptv/providers/<provider_id>/test")
    def iptv_provider_test(provider_id):
        try:
            return jsonify(current_manager().test_provider(provider_id))
        except (KeyError, ValueError, RuntimeError, XtreamError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/sync")
    def iptv_provider_sync(provider_id):
        try:
            return jsonify(current_manager().start_sync(provider_id))
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/status")
    def iptv_provider_status(provider_id):
        try:
            return jsonify(current_manager().get_provider(provider_id))
        except (KeyError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/categories")
    def iptv_categories(provider_id):
        try:
            return jsonify({"items": service(provider_id).store.categories(request.args.get("kind", "live"))})
        except (KeyError, ValueError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/items")
    def iptv_items(provider_id):
        try:
            return jsonify(service(provider_id).list_items(
                request.args.get("kind", "live"),
                category_id=request.args.get("category_id", ""),
                query=request.args.get("q", ""),
                page=request.args.get("page", 1),
                page_size=request.args.get("page_size", 30),
                favorites_only=request.args.get("favorites", "").lower() in {"1", "true", "yes"},
            ))
        except (KeyError, TypeError, ValueError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies")
    def iptv_movies(provider_id):
        try:
            filters = {
                "view": request.args.get("view", "provider"),
                "category": request.args.get("category", ""),
                "q": request.args.get("q", ""),
                "person_id": request.args.get("person_id", ""),
                "person_role": request.args.get("person_role", ""),
                "playlist_id": request.args.get("playlist_id", ""),
                "list_id": request.args.get("list_id", ""),
                "genre_id": request.args.get("genre_id", ""),
                "language": request.args.get("language", ""),
                "country": request.args.get("country", ""),
                "year_from": request.args.get("year_from", ""),
                "year_to": request.args.get("year_to", ""),
                "min_rating": request.args.get("min_rating", ""),
                "metadata_status": request.args.get("metadata_status", ""),
                "quality": request.args.get("quality", ""),
                "dubbed": request.args.get("dubbed", ""),
                "subtitled": request.args.get("subtitled", ""),
                "watched": request.args.get("watched", ""),
                "sort": request.args.get("sort", "recent"),
            }
            return jsonify(movie_service(provider_id).list_movies(
                filters, page=request.args.get("page", 1), page_size=request.args.get("page_size", 30)
            ))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/facets")
    def iptv_movie_facets(provider_id):
        try:
            return jsonify(movie_service(provider_id).facets())
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/projection/status")
    def iptv_movie_projection_status(provider_id):
        try:
            return jsonify(movie_service(provider_id).projection_status())
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/projection/retry")
    def iptv_movie_projection_retry(provider_id):
        try:
            return jsonify(movie_service(provider_id).retry_projection())
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/status")
    def iptv_movie_status(provider_id):
        try:
            return jsonify(movie_service(provider_id).enrichment_status())
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/metadata/status")
    def iptv_movie_metadata_status(provider_id):
        try:
            status = movie_service(provider_id).metadata_status(
                control_only=request.args.get("control_only", "").strip().lower() in {"1", "true", "yes"}
            )
            handoffs = getattr(current_manager(), 'handoffs', None)
            return jsonify(handoffs.add_job_progress(status, provider_id) if handoffs else status)
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/metadata/review")
    def iptv_movie_metadata_review(provider_id):
        try:
            return jsonify(movie_service(provider_id).metadata_review(
                request.args.get("view", "needs-review"),
                request.args.get("page", 1), request.args.get("page_size", 50),
                filters={
                    "q": request.args.get("q", ""),
                    "category": request.args.get("category", ""),
                    "playlist_id": request.args.get("playlist_id", ""),
                    "review_scope": request.args.get("review_scope", ""),
                    "review_reason": request.args.get("review_reason", ""),
                },
                evidence_reader=evidence_reader(provider_id),
            ))
        except sqlite3.Error:
            return jsonify(error='The provider movie catalog could not be read. Try again.'), 503
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/classification/preview")
    def iptv_movie_classification_preview(provider_id):
        try:
            data = request.get_json(silent=True) or {}
            authorize_review(data.get('review_revision'))
            return jsonify(movie_service(provider_id).classification_preview(data, evidence_reader=evidence_reader(provider_id)))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/classification/apply")
    def iptv_movie_classification_apply(provider_id):
        try:
            data = request.get_json(silent=True) or {}
            authorize_review(data.get('review_revision'))
            return jsonify(movie_service(provider_id).classification_apply(data, evidence_reader=evidence_reader(provider_id),
                                                                          authorize_review=authorize_review))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/match-jobs")
    def iptv_movie_match_jobs(provider_id):
        if (request.get_json(silent=True) or {}).get('method') == 'ai' and ai_provider() == 'chatgpt':
            return jsonify({'error': 'Use the selected provider job endpoint', 'code': 'ai_job_endpoint_required',
                'endpoint': f'/api/iptv/providers/{provider_id}/movies/ai/match-jobs'}), 409
        try:
            return jsonify(movie_service(provider_id).create_match_job(request.get_json(silent=True) or {},
                evidence_reader=evidence_reader(provider_id)))
        except (KeyError, TypeError, ValueError, RuntimeError, IPTVTMDBError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/match-jobs/<job_id>")
    def iptv_movie_match_job(provider_id, job_id):
        try:
            return jsonify(movie_service(provider_id).match_job(job_id))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/match-jobs/<job_id>/cancel")
    def iptv_movie_match_job_cancel(provider_id, job_id):
        try:
            return jsonify(movie_service(provider_id).cancel_match_job(job_id))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/match-jobs/<job_id>/apply")
    def iptv_movie_match_job_apply(provider_id, job_id):
        try:
            return jsonify(movie_service(provider_id).apply_match_job(job_id, request.get_json(silent=True) or {}))
        except (KeyError, TypeError, ValueError, RuntimeError, IPTVTMDBError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/rebuild/preview")
    def iptv_movie_rebuild_preview(provider_id):
        try:
            return jsonify(movie_service(provider_id).rebuild_preview(request.get_json(silent=True) or {}))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/rebuild/<job_id>")
    def iptv_movie_rebuild_job(provider_id, job_id):
        try:
            return jsonify(movie_service(provider_id).rebuild_job(job_id))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/rebuild/<job_id>/apply")
    def iptv_movie_rebuild_apply(provider_id, job_id):
        try:
            return jsonify(movie_service(provider_id).apply_rebuild(job_id, request.get_json(silent=True) or {}))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/rebuild/<job_id>/cancel")
    def iptv_movie_rebuild_cancel(provider_id, job_id):
        try:
            return jsonify(movie_service(provider_id).cancel_rebuild(job_id))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/fusion/preview")
    def iptv_movie_fusion_preview(provider_id):
        try:
            data = request.get_json(silent=True) or {}
            return jsonify(movie_service(provider_id).fusion_preview(limit=data.get("limit", 500)))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/fusion/apply")
    def iptv_movie_fusion_apply(provider_id):
        try:
            return jsonify(movie_service(provider_id).fusion_apply(request.get_json(silent=True) or {}))
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/prioritize")
    def iptv_movie_prioritize(provider_id):
        try:
            data = request.get_json(silent=True) or {}
            return jsonify({"prioritized": movie_service(provider_id).prioritize_movies(data.get("movie_keys") or [])})
        except (KeyError, TypeError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.put("/api/iptv/providers/<provider_id>/movies/enrichment/automatic-maintenance")
    @local_json
    def iptv_automatic_maintenance(data, provider_id):
        if set(data) != {'enabled'} or type(data['enabled']) is not bool:
            return jsonify(error='Supply an On or Off setting.'), 400
        try:
            manager = current_manager()
            if not manager.handoffs:
                return jsonify(error='Automatic matching is unavailable.'), 503
            owner = manager.movie_service(provider_id)
            manager.handoffs.set_enabled(owner, data['enabled'])
            return jsonify(manager.handoffs.add_job_progress(owner.metadata_status(control_only=True), provider_id))
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/enrichment/<action>")
    def iptv_movie_enrichment(provider_id, action):
        data = request.get_json(silent=True) or {}
        try:
            provider_movies = movie_service(provider_id)
            if action == "start":
                result = provider_movies.start_enrichment(consent=bool(data.get("consent")), diagnostic=bool(data.get("diagnostic")))
            elif action == "pause":
                result = provider_movies.pause_enrichment()
            elif action == "resume":
                result = provider_movies.resume_enrichment(continue_after_restart=bool(data.get("continue_after_restart")))
            elif action == "cancel":
                result = provider_movies.cancel_enrichment()
            elif action == "retry-failures":
                result = provider_movies.retry_failures()
            elif action == "re-evaluate-stale":
                result = provider_movies.re_evaluate_stale()
            else:
                raise KeyError("IPTV enrichment action was not found")
            return jsonify(result)
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/<movie_key>")
    def iptv_movie_detail(provider_id, movie_key):
        try:
            return jsonify(movie_service(provider_id).movie(movie_key))
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/<movie_key>/sources")
    def iptv_movie_sources(provider_id, movie_key):
        try:
            return jsonify({"items": movie_service(provider_id).sources(movie_key)})
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/<movie_key>/localization/<locale>")
    def iptv_movie_localization(provider_id, movie_key, locale):
        try:
            return jsonify(movie_service(provider_id).localization(movie_key, locale))
        except (KeyError, ValueError, RuntimeError, IPTVTMDBError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/<movie_key>/match/search")
    def iptv_movie_match_search(provider_id, movie_key):
        try:
            play_review = request.args.get('review_play') == '1'
            account = request.args.get('review_account_id', '') if play_review else None
            if play_review:
                if not account:
                    raise IPTVSelectionError('iptv_review_changed', 'Refresh the saved scan before searching.')
                authorize_review({'account_id': account})
            result = movie_service(provider_id).manual_search(
                movie_key, request.args.get("q", ""), request.args.get("year", 0),
                tmdb_id=request.args.get("tmdb_id"),
                **({'review_play_account': account} if play_review else {}))
            if play_review:
                authorize_review(result['review_revision'])
            return jsonify(result)
        except (KeyError, TypeError, ValueError, RuntimeError, IPTVTMDBError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/movies/<movie_key>/match/compare")
    def iptv_movie_match_compare(provider_id, movie_key):
        try:
            result = movie_service(provider_id).compare_review_matches(movie_key, evidence_reader=evidence_reader(provider_id))
            authorize_review(result['review_item']['review_revision'])
            return jsonify(result)
        except (KeyError, TypeError, ValueError, RuntimeError, IPTVTMDBError) as error:
            return error_response(error, provider_id)

    @app.route("/api/iptv/providers/<provider_id>/movies/<movie_key>/match", methods=["POST", "DELETE"])
    def iptv_movie_match(provider_id, movie_key):
        data = request.get_json(silent=True) or {}
        try:
            provider_movies = movie_service(provider_id)
            if request.method == "DELETE":
                provider_movies.remove_match(
                    movie_key,
                    reprocess=request.args.get("reprocess", "").lower() in {"1", "true", "yes"},
                )
                return jsonify({"success": True})
            revision = data.get('review_revision')
            authorize_review(revision)
            next_key = provider_movies.manual_match(movie_key, data.get("tmdb_id"),
                expected_category=data.get("expected_category"), expected_generation=data.get("catalog_generation"),
                **({'review_revision': revision, 'authorize_review': authorize_review,
                    'expected_candidate': data.get('expected_candidate')} if revision is not None else {}))
            return jsonify({"success": True, "movie_key": next_key})
        except (KeyError, TypeError, ValueError, RuntimeError, IPTVTMDBError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/movies/<movie_key>/favorite")
    def iptv_movie_favorite(provider_id, movie_key):
        data = request.get_json(silent=True) or {}
        try:
            favorite = movie_service(provider_id).set_favorite(movie_key, bool(data.get("favorite", True)))
            return jsonify({"success": True, "favorite": favorite})
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.route("/api/iptv/providers/<provider_id>/movies/<movie_key>/lists/<list_id>", methods=["POST", "DELETE"])
    def iptv_movie_list_membership(provider_id, movie_key, list_id):
        try:
            included = request.method == "POST"
            changed = movie_service(provider_id).set_list_membership(movie_key, list_id, included)
            return jsonify({"success": True, "included": changed})
        except (KeyError, ValueError, RuntimeError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/favorites")
    def iptv_favorites(provider_id):
        try:
            page = service(provider_id).list_favorites(
                kind=request.args.get("kind", ""),
                query=request.args.get("q", ""),
                page=request.args.get("page", 1),
                page_size=request.args.get("page_size", 60),
            )
            return jsonify(movie_service(provider_id).favorite_cards(page))
        except (KeyError, TypeError, ValueError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/items/<kind>/<item_id>")
    def iptv_item_detail(provider_id, kind, item_id):
        try:
            return jsonify(service(provider_id).detail(kind, item_id))
        except (KeyError, ValueError, XtreamError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/epg/<stream_id>")
    def iptv_epg(provider_id, stream_id):
        try:
            return jsonify({"items": service(provider_id).epg(stream_id, request.args.get("limit", 4))})
        except (KeyError, ValueError, XtreamError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/favorites/<kind>/<item_id>")
    def iptv_favorite(provider_id, kind, item_id):
        data = request.get_json(silent=True) or {}
        try:
            favorite = (movie_service(provider_id).set_source_favorite(item_id, bool(data.get("favorite", True)))
                        if kind == 'movie' else service(provider_id).set_favorite(kind, item_id, bool(data.get("favorite", True))))
            return jsonify({"success": True, "favorite": favorite})
        except (KeyError, ValueError) as error:
            return error_response(error, provider_id)

    @app.route("/api/iptv/providers/<provider_id>/lists", methods=["GET", "POST"])
    def iptv_lists(provider_id):
        provider_service = None
        try:
            provider_service = service(provider_id)
            if request.method == "POST":
                data = request.get_json(silent=True) or {}
                return jsonify(provider_service.create_list(data.get("name", ""))), 201
            return jsonify({"items": provider_service.lists(
                kind=request.args.get("kind", ""),
                item_id=request.args.get("item_id", ""),
                include_system=request.args.get("include_system", "").lower() in {"1", "true", "yes"},
            )})
        except (KeyError, ValueError) as error:
            return error_response(error, provider_id)

    @app.route("/api/iptv/providers/<provider_id>/lists/<list_id>", methods=["PATCH", "DELETE"])
    def iptv_list_detail(provider_id, list_id):
        try:
            provider_service = service(provider_id)
            if request.method == "DELETE":
                return jsonify({"success": provider_service.delete_list(list_id)})
            data = request.get_json(silent=True) or {}
            return jsonify(provider_service.rename_list(list_id, data.get("name", "")))
        except (KeyError, ValueError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/lists/<list_id>/items")
    def iptv_list_items(provider_id, list_id):
        try:
            return jsonify(service(provider_id).list_entries(
                list_id,
                kind=request.args.get("kind", ""),
                query=request.args.get("q", ""),
                page=request.args.get("page", 1),
                page_size=request.args.get("page_size", 60),
            ))
        except (KeyError, TypeError, ValueError) as error:
            return error_response(error, provider_id)

    @app.route(
        "/api/iptv/providers/<provider_id>/lists/<list_id>/items/<kind>/<item_id>",
        methods=["POST", "DELETE", "PATCH"],
    )
    def iptv_list_item(provider_id, list_id, kind, item_id):
        data = request.get_json(silent=True) or {}
        try:
            provider_service = service(provider_id)
            if request.method == "PATCH":
                changed = provider_service.move_list_item(list_id, kind, item_id, data.get("direction"))
            else:
                changed = provider_service.set_list_item(list_id, kind, item_id, request.method == "POST")
            return jsonify({"success": True, "changed": bool(changed)})
        except (KeyError, ValueError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/history/<kind>/<item_id>")
    def iptv_history(provider_id, kind, item_id):
        data = request.get_json(silent=True) or {}
        try:
            owner = service(provider_id)
            if "token" in data:
                return jsonify({"success": True, "changed": owner.record_playback(kind, item_id, data)})
            # Older served clients write only their existing Recent history.
            owner.store.update_history(kind,item_id,data.get("position_seconds"),data.get("duration_seconds"),
                                       data.get("completed"),account_key=owner.provider_key())
            return jsonify({"success": True})
        except (KeyError, TypeError, ValueError) as error:
            return error_response(error, provider_id)

    @app.post("/api/iptv/providers/<provider_id>/history/hide")
    def iptv_hide_history(provider_id):
        data = request.get_json(silent=True) or {}
        try:
            owner = service(provider_id)
            changed = owner.store.hide_home(data["account_key"], data["kind"], data["item_id"],
                                            data.get("parent_id") or "", data.get("revision"), data.get("generation"))
            return jsonify({"success": True, "changed": changed})
        except (KeyError, TypeError, ValueError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/recent")
    def iptv_recent(provider_id):
        try:
            return jsonify({"items": service(provider_id).recent(request.args.get("limit", 12))})
        except (KeyError, TypeError, ValueError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/history/image/<key>")
    def iptv_saved_artwork(provider_id, key):
        try:
            return send_file(service(provider_id).history_image(key), max_age=86400, conditional=True)
        except (KeyError, FileNotFoundError):
            return "", 404

    @app.get("/api/iptv/providers/<provider_id>/image/<kind>/<item_id>")
    def iptv_image(provider_id, kind, item_id):
        try:
            path = service(provider_id).cached_image(
                kind,
                item_id,
                backdrop=request.args.get("backdrop") == "1",
            )
            return send_file(path, max_age=86400, conditional=True)
        except (KeyError, FileNotFoundError, ValueError):
            return "", 404

    @app.post("/api/iptv/providers/<provider_id>/playback")
    def iptv_playback_start(provider_id):
        data = request.get_json(silent=True) or {}
        try:
            port = request.environ.get("SERVER_PORT") or "5000"
            local_base_url = f"http://127.0.0.1:{port}"
            return jsonify(service(provider_id).start_playback(
                data.get("kind"),
                data.get("item_id"),
                data.get("extension"),
                data.get("title"),
                local_base_url=local_base_url, intent=data.get("intent", "normal"),
                parent_id=data.get("parent_id", ""), account_key=data.get("account_key", ""),
                expected_tmdb_id=data.get("expected_tmdb_id"),
                expected_target={k: data[k] for k in ("season_number", "episode_number", "epg_channel_id") if k in data},
            ))
        except IPTVSeekUnavailable as error:
            return jsonify({"error":{"code":"iptv_seek_unavailable","message":str(error)}}), 409
        except (KeyError, ValueError, RuntimeError, XtreamError) as error:
            return error_response(error, provider_id)

    @app.get("/api/iptv/providers/<provider_id>/playback/<token>/<filename>")
    def iptv_playback_file(provider_id, token, filename):
        try:
            path = service(provider_id).playback_file(token, filename)
            response = send_file(path, conditional=False)
            response.headers["Cache-Control"] = "no-store" if filename.endswith(".m3u8") else "public, max-age=60"
            return response
        except (KeyError, FileNotFoundError):
            return "", 404

    @app.get("/api/iptv/providers/<provider_id>/upstream/<token>")
    def iptv_playback_upstream(provider_id, token):
        try:
            owner = service(provider_id)
            upstream = owner.open_upstream(token, request.headers.get("Range", ""))
        except (KeyError, FileNotFoundError):
            return "", 404
        headers = {}
        for name in ("Content-Length", "Content-Range", "Accept-Ranges"):
            value = upstream.headers.get(name)
            if value:
                headers[name] = value
        return Response(
            stream_with_context(_iter_upstream_chunks(upstream, on_complete=lambda size: owner.confirm_asset_read(token, upstream, size))),
            status=getattr(upstream, "status", 200),
            content_type=upstream.headers.get("Content-Type", "application/octet-stream"),
            headers=headers,
            direct_passthrough=True,
        )

    @app.delete("/api/iptv/providers/<provider_id>/playback/<token>")
    def iptv_playback_stop(provider_id, token):
        try:
            return jsonify({"success": service(provider_id).stop_playback(token)})
        except KeyError as error:
            return error_response(error, provider_id)
