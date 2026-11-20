"""Local JSON admission and composition for the Movie YouTube source."""
import re
from flask import jsonify
from services.ai_routes import local_json
from services.ai_provider import AIProviderError
from services.youtube_playlist import YouTubePlaylistError


def register_youtube_review_routes(app, youtube):
    @app.post('/api/youtube/review-search')
    @local_json(max_bytes=4096)
    def youtube_review_search(data):
        if set(data) - {'title', 'year', 'page_token'} or any(not isinstance(value, str) for value in data.values()):
            raise AIProviderError('invalid_search_request')
        title = data.get('title', '').strip()
        year = data.get('year', '')
        token = data.get('page_token', '')
        if not 1 <= len(title) <= 300 or (year and not re.fullmatch(r'[0-9]{4}', year)) or len(token) > 512:
            raise AIProviderError('invalid_search_request')
        try:
            return jsonify(youtube.search_reviews(title, year, token))
        except YouTubePlaylistError as error:
            return jsonify(error={'code': 'youtube_search_failed', 'message': str(error)}), 422


def register_youtube_movie_routes(app, search_factory, provider, jobs_factory, check_permission):
    @app.post('/api/youtube/movie-search/status')
    @local_json
    def youtube_movie_status(data):
        if set(data) != {'search_id'} or not isinstance(data['search_id'], str):
            raise AIProviderError('invalid_search_request')
        try:
            return jsonify(search_factory().snapshot(data['search_id']))
        except YouTubePlaylistError as error:
            return jsonify(error={'code': 'youtube_search_expired', 'message': str(error)}), 422

    @app.post('/api/youtube/movie-search')
    @local_json
    def youtube_movie_search(data):
        if set(data) - {'tmdb_id', 'search_id'} or any(not isinstance(v, (str, int)) or isinstance(v, bool) for v in data.values()):
            raise AIProviderError('invalid_search_request')
        try:
            return jsonify(search_factory().search(**data))
        except YouTubePlaylistError as error:
            return jsonify(error={'code': 'youtube_search_failed', 'message': str(error)}), 422

    @app.post('/api/ai/youtube/movie-search')
    @local_json
    def youtube_movie_assist(data):
        if (set(data) != {'search_id', 'request_key'} or
                not isinstance(data['search_id'], str) or not 1 <= len(data['search_id']) <= 64):
            raise AIProviderError('invalid_search_request')
        selection = provider.snapshot('F6', domain_id=data['search_id'])
        if selection.provider != 'chatgpt':
            raise AIProviderError('select_chatgpt_in_settings', 409)
        check_permission(selection)
        try:
            search_factory().snapshot(data['search_id'])
        except YouTubePlaylistError as error:
            return jsonify(error={'code': 'youtube_search_expired', 'message': str(error)}), 422
        jobs = jobs_factory()
        operation = jobs.store.create('F6', selection, {'search_id': data['search_id']}, data['request_key'])
        jobs.start(operation['id'])
        return jsonify(operation), 202
