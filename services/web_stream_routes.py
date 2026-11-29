from flask import jsonify, request

from services.web_stream_history import WebSourceError


def register_web_stream_routes(app, owner):
    methods = {'launch': 'launch', 'resolve': 'resolve', 'opened': 'open_saved', 'hide': 'hide', 'progress': 'progress'}

    @app.post('/api/web-history/<action>')
    def web_stream_history_action(action):
        if action not in methods:
            return jsonify(error={'code': 'unknown_action', 'message': 'Unknown web history action.'}), 404
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error={'code': 'invalid_source', 'message': 'A web source is required.'}), 400
        try:
            return jsonify(getattr(owner(), methods[action])(data))
        except WebSourceError as error:
            return jsonify(error={'code': error.code, 'message': str(error)}), error.status
        except (ValueError, KeyError, TypeError):
            return jsonify(error={'code': 'invalid_source', 'message': 'Invalid or expired web source.'}), 400
        except Exception:
            app.logger.exception('Could not read or write web playback history (%s)', action)
            return jsonify(error={'code': 'web_history_unavailable', 'message': 'The saved web source is unavailable. Try again.'}), 503
