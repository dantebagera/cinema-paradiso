"""Launch the existing IPTV bulk job from a completed provider enrichment run."""
import logging
import sqlite3
import threading
from functools import partial

from .ai_jobs import AIJobError, BULK_MAX_CALLS, IPTVReviewEvidence, supports_bulk_catalog_resume
from .ai_provider import AIProviderError, AISelection
from .chatgpt_skills import IPTV_INTERPRETATION_PROTOCOL_HASH
from .iptv_movie_store import IPTVSelectionError


def bulk_scan_options(count, size):
    """First-pass estimate and existing bounded repair allowance for calculated jobs."""
    initial = (count + size - 1) // size
    if initial > BULK_MAX_CALLS:
        minimum = (count + BULK_MAX_CALLS - 1) // BULK_MAX_CALLS
        raise IPTVSelectionError('bulk_budget_too_large',
            f'Choose at least {minimum:,} titles per request or narrow the selection.')
    repair_size = min(size, 50)
    repairs = (count + repair_size - 1) // repair_size
    return {'titles_per_request': size, 'estimated_first_pass_requests': initial,
            'bulk_call_budget': min(BULK_MAX_CALLS, 3 * (initial + 2 * repairs))}


def create_bulk_scan(service, selection, resolved, request_key, options, *, run_id=None):
    if not resolved['source_keys']:
        raise AIProviderError('empty_selection')
    request = {'selection_snapshot': resolved, 'bulk_protocol_hash': IPTV_INTERPRETATION_PROTOCOL_HASH,
               'bulk_auto_apply': True, 'bulk_auto_classify': True, **options}
    if run_id:
        request['enrichment_run_id'] = run_id
    return service.store.create('F5', selection, request, request_key)


def continue_bulk_scan(service, previous, provider, iptv_factory, check_permission, *, revision, request_key,
                       extra_calls=None, recheck=False, reconnect_account_id=None):
    selection = AISelection(**previous['selection'])
    check_permission(selection)
    if previous['request'].get('bulk_auto_apply') and provider.snapshot('F5', domain_id=selection.domain_id) != selection:
        raise AIProviderError('bulk_configuration_changed', 409)
    run_id = previous['request'].get('enrichment_run_id')
    refresh_supported = supports_bulk_catalog_resume(previous['request'])
    owner = iptv_factory(selection.domain_id) if iptv_factory and (run_id or refresh_supported) else None
    if run_id and (owner is None or not owner.store.maintenance_run_authorized(run_id)):
        raise AIProviderError('automatic_matching_stopped', 409)
    if reconnect_account_id and previous['request'].get('bulk_protocol_hash') != IPTV_INTERPRETATION_PROTOCOL_HASH:
        raise AIProviderError('bulk_protocol_changed', 409)
    refresh_catalog = None
    if refresh_supported and owner is not None:
        filters = previous['request']['selection_snapshot'].get('filters') or {}
        evidence = IPTVReviewEvidence(selection.domain_id, lambda: provider.connection_selection().account_id,
            lambda: service.store, expected_account=selection.account_id) if filters.get('review_reason') else None
        refresh_catalog = partial(owner.bulk_catalog_continuation, evidence_reader=evidence,
                                  **({'enrichment_run_id': run_id} if run_id else {}))
    reconnect = {'reconnect_account_id': reconnect_account_id} if reconnect_account_id else {}
    return service.store.continue_job(previous['id'], revision, request_key, extra_calls=extra_calls,
        refresh_catalog=refresh_catalog, recheck_search_limits=recheck, **reconnect)


class IPTVMaintenanceHandoffs:
    def __init__(self, provider, jobs, check_permission, *, job_store=None):
        self.provider = provider
        self.jobs = jobs
        self.job_store = job_store or (lambda: self.jobs().store)
        self.check_permission = check_permission
        self.lock = threading.RLock()
        self._timer = None
        self._closed = False

    def close(self):
        with self.lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()

    def recover(self, manager, *, provider_id=None, account_id=None):
        with self.lock:
            if self._closed:
                return
            retry = False
            try:
                ids = [provider_id] if provider_id else manager.providers_with_pending_maintenance()
                for identity in ids:
                    retry |= self.reconcile(manager.movie_service(identity), account_id=account_id)
                # A process may exit before its initial start or just after reconnect.
                if not provider_id:
                    binding = self.provider.iptv_handoff_binding()
                    active_account = binding['account_id']
                    if active_account and (not account_id or active_account == account_id):
                        retry |= self._resume_connected(manager, active_account)
            except (sqlite3.Error, OSError):
                logging.getLogger(__name__).exception('Could not read IPTV automatic matching state')
                retry = True
            if retry and self._timer is None:
                def retry_pending():
                    with self.lock:
                        self._timer = None
                    self.recover(manager)
                self._timer = threading.Timer(10, retry_pending)
                self._timer.daemon = True
                self._timer.start()

    def _resume_connected(self, manager, account_id):
        if not (manager.root.parent / 'ai' / 'ai.sqlite').is_file():
            return False
        retry_slot = False
        for identity in self.job_store().orphaned_initial_enrichment_jobs(account_id):
            job = self.job_store().snapshot(identity)
            try:
                owner = manager.movie_service(job['selection']['domain_id'])
                self._recover_initial_job(owner, job)
            except (AIProviderError, AIJobError, IPTVSelectionError) as error:
                retry_slot |= error.code in ('bulk_job_already_active', 'bulk_apply_active', 'iptv_projection_in_progress')
            except KeyError:
                continue
        for identity in self.job_store().automatic_jobs_waiting_for_reconnect(account_id):
            service = self.jobs()
            job = service.store.snapshot(identity)
            try:
                resumed = continue_bulk_scan(service, job, self.provider, manager.movie_service, self.check_permission,
                    revision=job['revision'], request_key=f"reconnect-{identity}-{job['revision']}",
                    reconnect_account_id=account_id)
                service.start(resumed['id'])
            except (AIProviderError, AIJobError, IPTVSelectionError) as error:
                service.store.record_handoff_blocker(identity, account_id, job['revision'], error.code)
                retry_slot |= error.code in ('bulk_job_already_active', 'bulk_apply_active', 'iptv_projection_in_progress')
            except KeyError:
                continue  # Removed provider.
        return retry_slot

    def _recover_initial_job(self, owner, job):
        run_id = job['request']['enrichment_run_id']
        def authorize():
            if not owner.store.maintenance_run_authorized(run_id):
                raise AIProviderError('automatic_matching_stopped', 409)
            if job['request'].get('bulk_protocol_hash') != IPTV_INTERPRETATION_PROTOCOL_HASH:
                raise AIProviderError('bulk_protocol_changed', 409)
            current = self.provider.snapshot('F5', domain_id=owner.provider_id)
            if current.public() != job['selection']:
                raise AIProviderError('bulk_configuration_changed', 409)
            self.check_permission(current)

        try:
            recovered = self.job_store().recover_queued_enrichment_job(job['id'], require_claim=True,
                authorize=authorize, refresh_catalog=lambda *args: owner.bulk_catalog_continuation(
                    *args, enrichment_run_id=run_id))
        except (AIProviderError, AIJobError, IPTVSelectionError) as error:
            owner.store.update_maintenance_handoff(run_id, state='linked', job_id=job['id'], wait_reason=error.code)
            raise
        if recovered:
            self.jobs().start(recovered['id'])
            owner.store.update_maintenance_handoff(run_id, state='linked', job_id=job['id'])
        return recovered

    def set_enabled(self, owner, enabled):
        with self.lock:
            if not enabled:
                self._link_created_jobs_before_stop(owner)
            owner.store.set_automatic_maintenance(enabled)
            if not enabled:
                for linked in owner.store.linked_maintenance_jobs():
                    self._cancel_linked_job(linked['job_id'])

    def cancel_enrichment(self, owner, cancel_worker):
        with self.lock:
            current = owner.store.worker_control_status().get('maintenance_handoff')
            if current and current['state'] == 'pending':
                self._link_created_jobs_before_stop(owner, run_id=current['run_id'])
            status = cancel_worker()
            handoff = status.get('maintenance_handoff')
            if handoff and handoff['job_id']:
                self._cancel_linked_job(handoff['job_id'])
            return status

    def _link_created_jobs_before_stop(self, owner, *, run_id=None):
        # A crash can leave the saved AI job one commit ahead of its provider link.
        for intent in owner.store.pending_maintenance_handoffs():
            if run_id is None or run_id == intent['run_id']:
                job_id = self.jobs().store.enrichment_job_id(intent['binding'].get('account_id'), intent['run_id'])
                if job_id:
                    owner.store.update_maintenance_handoff(intent['run_id'], job_id=job_id, state='linked')

    def _cancel_linked_job(self, job_id):
        service = self.jobs()
        try:
            job = service.store.snapshot(job_id)
        except AIJobError as error:
            if error.code != 'job_not_found':
                raise
            return
        if job['cursor'].get('bulk_web_research', {}).get('active'):
            return
        if job['state'] in ('queued', 'running', 'paused', 'paused_budget', 'interrupted'):
            service.cancel(job_id, job['revision'], run_number=job['cursor'].get('run_number', 0))

    def signed_out(self, manager, account_id):
        with self.lock:
            for identity in manager.providers_with_pending_maintenance(include_collecting=True):
                manager.movie_service(identity).store.stop_maintenance_for_account(account_id)

    def add_job_progress(self, status, provider_id):
        handoff = status.get('maintenance_handoff')
        if handoff and handoff.get('job_id'):
            account_id = self.provider.iptv_handoff_binding()['account_id']
            progress = self.job_store().enrichment_job_progress(handoff['job_id'], account_id, provider_id)
            if progress is not None:
                status['maintenance_handoff'] = {**handoff, 'job': progress}
            else:
                status['maintenance_handoff'] = {**handoff, 'wait_reason': 'matching_status_unavailable'}
        return status

    def reconcile(self, owner, *, account_id=None):
        """Return whether a busy job slot needs another check after this dispatch."""
        retry_slot = False
        with self.lock:
            for intent in owner.store.pending_maintenance_handoffs():
                binding = intent['binding']
                if account_id and binding.get('account_id') != account_id:
                    continue
                try:
                    self._launch(owner, intent)
                except (AIJobError, AIProviderError, IPTVSelectionError) as error:
                    owner.store.update_maintenance_handoff(intent['run_id'], wait_reason=error.code)
                    retry_slot |= error.code in ('bulk_job_already_active', 'bulk_apply_active', 'iptv_projection_in_progress')
        return retry_slot

    def _launch(self, owner, intent):
        run_id, binding = intent['run_id'], intent['binding']
        service = self.jobs()
        existing = service.store.enrichment_job_id(binding.get('account_id'), run_id)
        if existing:
            job = service.store.snapshot(existing)
            if job['state'] == 'interrupted':
                self._recover_initial_job(owner, job)
        else:
            resolved = owner.store.maintenance_handoff_selection(run_id)
            if not resolved['source_keys']:
                owner.store.update_maintenance_handoff(run_id, state='empty')
                return
            selection = self.provider.snapshot('F5', domain_id=owner.provider_id)
            if binding.get('protocol_hash') != IPTV_INTERPRETATION_PROTOCOL_HASH:
                raise AIProviderError('bulk_protocol_changed')
            if not binding.get('account_id') or selection.provider != 'chatgpt' or any(
                    binding.get(key) != getattr(selection, key) for key in ('account_id', 'model', 'config_generation')):
                raise AIProviderError('bulk_configuration_changed')
            self.check_permission(selection)
            options = bulk_scan_options(len(resolved['source_keys']), 100)
            job = create_bulk_scan(service, selection, resolved, intent['request_key'], options, run_id=run_id)
        if job['state'] == 'queued':
            if existing:
                current = self.provider.snapshot('F5', domain_id=owner.provider_id)
                if current.public() != job['selection']:
                    raise AIProviderError('bulk_configuration_changed')
                self.check_permission(current)
            service.start(job['id'])
        owner.store.update_maintenance_handoff(run_id, job_id=job['id'], state='linked')
