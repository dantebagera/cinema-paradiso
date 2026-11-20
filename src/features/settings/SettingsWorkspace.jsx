import Badge from '../../components/ui/Badge.jsx';
import SettingsPanel from '../../components/ui/SettingsPanel.jsx';
import Button from '../../components/ui/Button.jsx';
import DialogShell, { DialogActions, DialogHeader } from '../../components/ui/DialogShell.jsx';
import FormField, { Input, Select } from '../../components/ui/FormField.jsx';
import AcquisitionProfiles from './AcquisitionProfiles.jsx';
import StreamerSettings from './StreamerSettings.jsx';
import TVSettings from './TVSettings.jsx';
import ChatGPTSettings from '../ai/ChatGPTSettings.jsx';
import IPTVMetadataSettings from '../iptv/IPTVMetadataSettings.jsx';
import { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  CirclePlus,
  Clapperboard,
  Compass,
  Database,
  Download,
  ExternalLink,
  Eye,
  EyeOff,
  Folder,
  Link as LinkIcon,
  Loader2,
  MonitorPlay,
  PlugZap,
  Radio,
  RefreshCcw,
  Save,
  Search,
  Server,
  ShieldCheck,
  Trash2,
  Wand2,
  X,
  Youtube,
} from 'lucide-react'
import { fetchJson } from '../../api/client.js'
import { iptvApi } from '../../api/iptv.js'
import { setTorrentHandlingConfig } from '../../api/qbittorrent.js'
import MetadataAuthorityPanel from '../../components/MetadataAuthorityPanel.jsx'
import { restoreWorkspaceScroll } from '../../components/movie-card/expandedCardViewport.js'
import { cx, formatCount } from '../../utils/appUtils.js'
import { buildOllamaModelGroups, CUSTOM_OLLAMA_MODEL_VALUE } from './ollamaModels.js'

const emptySettingsState = {
  library: { directory: '', directories: [''], showAdultMovies: true },
  appData: { user_data_dir: '', tmdb_cache_dir: '' },
  plex: { url: '', token: '' },
  prowlarr: {
    url: '',
    key: '',
    indexers: [],
    trusted_release_indexers: [],
    download_default_quality: '1080p',
    download_indexer_mode: 'release'
  },
  qbittorrent: {
    mode: 'embedded',
    download_dir: '',
    incomplete_dir: '',
    effective_download_dir: '',
    effective_incomplete_dir: '',
    download_dir_in_library: true,
    installed: false,
    running: false,
    supported: true,
    version: '',
    latest_version: '',
    update_available: false
  },
  tmdb: { key: '', includeAdult: false },
  youtube: { key: '', configured: false, keyHint: '', trailerRegion: 'EG' },
  streaming: {
    enabled: true,
    label: 'Stream',
    provider: 'custom',
    providers: [],
    streamers: [],
    tv_streamer_id: '',
    url_template: 'https://streamimdb.ru/embed/movie/{tmdb_id}'
  },
  iptv: {
    provider_id: '',
    name: '',
    server_url: '',
    username: '',
    password: '',
    usernameHint: '',
    configured: false,
    allowInsecureTls: false,
    counts: { live: 0, movie: 0, series: 0 },
    ffmpegAvailable: false
  },
  ollama: { url: '', model: '', candidateLimit: 15 },
  aiControl: {
    enabled: true,
    trusted_indexers: [],
    trusted_indexers_configured: false,
    ollama_curated_lists: false,
    indexers: []
  },
  player: {
    mode: 'os_default',
    preferred_audio_languages: ['original', 'en'],
    preferred_subtitle_languages: ['en'],
    prefer_forced_subtitles: false,
    prefer_hearing_impaired_subtitles: false,
    resume_enabled: true,
    minimum_resume_seconds: 30,
    completion_threshold: 0.92,
    auto_mark_completed_watched: true,
    hardware_decoding: 'safe_auto',
    hdr_handling: 'auto',
    tone_mapping: 'auto',
    audio_output: 'auto',
    audio_downmix: 'auto',
    audio_passthrough: [],
    subtitle_style: {
      font: 'Segoe UI',
      size: 46,
      position: 100,
      color: '#FFFFFFFF',
      border_size: 2,
      border_color: '#FF000000',
      background_color: '#00000000'
    },
    subtitle_storage: 'cache',
    auto_subtitle_search: false,
    keyboard_shortcuts: {},
    providers: {
      opensubtitles: {
        enabled: false,
        authentication_mode: 'api_key_only',
        username: '',
        api_key: '',
        password: '',
        username_configured: false,
        api_key_configured: false,
        password_configured: false
      },
      subdl: {
        enabled: false,
        api_key: '',
        api_key_configured: false
      }
    }
  }
};

const emptyPlayerRuntime = {
  state: 'missing',
  ready: false,
  detail: '',
  player_version: '',
  mpv_version: '',
  qt_version: '',
  architecture: '',
  notices: [],
  os_fallback_available: true
};

function languageListText(values) {
  return (Array.isArray(values) ? values : []).join(', ');
}

function parseLanguageListText(value) {
  return String(value || '').split(',').map((entry) => entry.trim()).filter(Boolean);
}

function playerForm(payload = {}) {
  const providers = payload.providers || {};
  const opensubtitles = providers.opensubtitles || {};
  const subdl = providers.subdl || {};
  return {
    ...emptySettingsState.player,
    ...payload,
    preferred_audio_languages: payload.preferred_audio_languages || emptySettingsState.player.preferred_audio_languages,
    preferred_subtitle_languages: payload.preferred_subtitle_languages || emptySettingsState.player.preferred_subtitle_languages,
    audio_passthrough: payload.audio_passthrough || [],
    subtitle_style: {
      ...emptySettingsState.player.subtitle_style,
      ...(payload.subtitle_style || {})
    },
    keyboard_shortcuts: payload.keyboard_shortcuts || {},
    providers: {
      opensubtitles: {
        enabled: Boolean(opensubtitles.enabled),
        authentication_mode: opensubtitles.authentication_mode || 'api_key_only',
        username: '',
        api_key: '',
        password: '',
        username_configured: Boolean(opensubtitles.username_configured),
        api_key_configured: Boolean(opensubtitles.api_key_configured),
        password_configured: Boolean(opensubtitles.password_configured)
      },
      subdl: {
        enabled: Boolean(subdl.enabled),
        api_key: '',
        api_key_configured: Boolean(subdl.api_key_configured)
      }
    }
  };
}

function iptvProviderForm(provider = null) {
  if (!provider) return { ...emptySettingsState.iptv, name: '' };
  return {
    provider_id: provider.provider_id || '',
    name: provider.name || '',
    server_url: provider.server_url || '',
    username: '',
    password: '',
    usernameHint: provider.username_hint || '',
    configured: Boolean(provider.configured),
    allowInsecureTls: Boolean(provider.allow_insecure_tls),
    counts: provider.counts || emptySettingsState.iptv.counts,
    ffmpegAvailable: Boolean(provider.playback?.ffmpeg_available)
  };
}

export default function SettingsWorkspace({ notify, onReviewUnmatched, onReviewIdentities, onStreamingConfigChanged,
  active = true, iptvSettingsRequest = 0 }) {
  const iptvPanel = useRef(null);
  useEffect(() => {
    if (iptvSettingsRequest && iptvPanel.current) {
      iptvPanel.current.querySelector('details').open = true;
      const workspace = iptvPanel.current.closest('.workspace');
      if (workspace) {
        const top = workspace.scrollTop + iptvPanel.current.getBoundingClientRect().top - workspace.getBoundingClientRect().top;
        // A targeted setup request supersedes the section's saved scroll position.
        return restoreWorkspaceScroll(top, workspace);
      }
    }
  }, [iptvSettingsRequest]);
  const [forms, setForms] = useState(emptySettingsState);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState({});
  const [statuses, setStatuses] = useState({});
  const [revealed, setRevealed] = useState({});
  const [iptvProviders, setIPTVProviders] = useState([]);
  const [selectedIPTVProviderId, setSelectedIPTVProviderId] = useState('');
  const [addingIPTVProvider, setAddingIPTVProvider] = useState(false);
  const [downloadIndexerDialog, setDownloadIndexerDialog] = useState(null);
  const [trustedIndexerDialogOpen, setTrustedIndexerDialogOpen] = useState(false);
  const [aiControlIndexerDialogOpen, setAiControlIndexerDialogOpen] = useState(false);
  const [ollamaModelCatalog, setOllamaModelCatalog] = useState({
    configured_model: '',
    cloud_models: [],
    local_models: [],
    warnings: [],
    access_scan: null
  });
  const [ollamaCustomModel, setOllamaCustomModel] = useState(false);
  const [ollamaExactModel, setOllamaExactModel] = useState('');
  const [playerRuntime, setPlayerRuntime] = useState(emptyPlayerRuntime);
  const [playerLanguageDrafts, setPlayerLanguageDrafts] = useState(() => ({
    audio: languageListText(emptySettingsState.player.preferred_audio_languages),
    subtitles: languageListText(emptySettingsState.player.preferred_subtitle_languages)
  }));
  const editedFieldsRef = useRef(new Set());
  const ollamaModelGroups = buildOllamaModelGroups(ollamaModelCatalog, forms.ollama.model);

  useEffect(() => {
    let cancelled = false;
    async function loadSettings() {
      setLoading(true);
      const ollamaModelsRequest = fetchJson('/api/ollama/models').catch((error) => ({
        configured_model: '',
        cloud_models: [],
        local_models: [],
        warnings: [error.message],
        access_scan: null
      }));
      const requests = await Promise.allSettled([
        fetchJson('/api/config'),
        fetchJson('/api/app-data/config'),
        fetchJson('/api/plex/config'),
        fetchJson('/api/prowlarr/config'),
        fetchJson('/api/qbittorrent/config'),
        fetchJson('/api/tmdb/config'),
        fetchJson('/api/youtube/config'),
        fetchJson('/api/streaming/config'),
        iptvApi.providers(),
        fetchJson('/api/ollama/config'),
        ollamaModelsRequest,
        fetchJson('/api/ai-control/config'),
        fetchJson('/api/player/config'),
        fetchJson('/api/player/status')
      ]);
      if (cancelled) return;
      const [library, appData, plex, prowlarr, qbittorrent, tmdb, youtube, streaming, iptv, ollama, ollamaModels, aiControl, player, playerStatus] = requests;
      const loadedIPTVProviders = iptv.status === 'fulfilled' ? (iptv.value.providers || []) : [];
      const loadedIPTVProviderId = loadedIPTVProviders.some((provider) => provider.provider_id === iptv.value?.last_selected_provider_id)
        ? iptv.value.last_selected_provider_id
        : (loadedIPTVProviders[0]?.provider_id || '');
      const loadedIPTVProvider = loadedIPTVProviders.find((provider) => provider.provider_id === loadedIPTVProviderId) || null;
      const loadedForms = {
        library: library.status === 'fulfilled' ? {
          directory: library.value.directory || '',
          directories: (library.value.directories && library.value.directories.length ? library.value.directories : [library.value.directory || '']).filter((path) => path !== ''),
          showAdultMovies: library.value.show_adult_movies !== false
        } : { directory: '', directories: [''], showAdultMovies: true },
        appData: appData.status === 'fulfilled' ? {
          user_data_dir: appData.value.user_data_dir || '',
          tmdb_cache_dir: appData.value.tmdb_cache_dir || ''
        } : { user_data_dir: '', tmdb_cache_dir: '' },
        plex: plex.status === 'fulfilled' ? { url: plex.value.url || '', token: plex.value.token || '' } : { url: '', token: '' },
        prowlarr: prowlarr.status === 'fulfilled' ? {
          url: prowlarr.value.url || '',
          key: prowlarr.value.key || '',
          indexers: prowlarr.value.indexers || [],
          trusted_release_indexers: prowlarr.value.trusted_release_indexers || [],
          download_default_quality: prowlarr.value.download_default_quality || '1080p',
          ...downloadPolicyForm(prowlarr.value)
        } : emptySettingsState.prowlarr,
        qbittorrent: qbittorrent.status === 'fulfilled' ? qbittorrent.value : emptySettingsState.qbittorrent,
        tmdb: tmdb.status === 'fulfilled' ? { key: tmdb.value.key || '', includeAdult: Boolean(tmdb.value.include_adult) } : { key: '', includeAdult: false },
        youtube: youtube.status === 'fulfilled' ? {
          key: '',
          configured: Boolean(youtube.value.configured),
          keyHint: youtube.value.key_hint || '',
          trailerRegion: youtube.value.trailer_region || 'EG'
        } : emptySettingsState.youtube,
        streaming: streaming.status === 'fulfilled' ? streamingForm(streaming.value) : emptySettingsState.streaming,
        iptv: loadedIPTVProvider ? {
          provider_id: loadedIPTVProvider.provider_id,
          name: loadedIPTVProvider.name || '',
          server_url: loadedIPTVProvider.server_url || '',
          username: '',
          password: '',
          usernameHint: loadedIPTVProvider.username_hint || '',
          configured: Boolean(loadedIPTVProvider.configured),
          allowInsecureTls: Boolean(loadedIPTVProvider.allow_insecure_tls),
          counts: loadedIPTVProvider.counts || emptySettingsState.iptv.counts,
          ffmpegAvailable: Boolean(loadedIPTVProvider.playback?.ffmpeg_available)
        } : emptySettingsState.iptv,
        ollama: ollama.status === 'fulfilled' ? {
          url: ollama.value.url || '',
          model: ollama.value.model || '',
          candidateLimit: ollama.value.candidate_limit || 15
        } : { url: '', model: '', candidateLimit: 15 },
        aiControl: aiControl.status === 'fulfilled' ? {
          enabled: aiControl.value.enabled !== false,
          trusted_indexers: aiControl.value.trusted_indexers || [],
          trusted_indexers_configured: Boolean(aiControl.value.trusted_indexers_configured),
          ollama_curated_lists: Boolean(aiControl.value.ollama_curated_lists),
          indexers: aiControl.value.indexers || []
        } : emptySettingsState.aiControl,
        player: player.status === 'fulfilled'
          ? playerForm(player.value)
          : playerForm()
      };
      setIPTVProviders(loadedIPTVProviders);
      setSelectedIPTVProviderId(loadedIPTVProviderId);
      setForms((current) => {
        const merged = { ...loadedForms };
        editedFieldsRef.current.forEach((key) => {
          const [section, field] = key.split('.');
          if (!current[section] || !merged[section]) return;
          merged[section] = { ...merged[section], [field]: current[section][field] };
        });
        return merged;
      });
      setPlayerLanguageDrafts({
        audio: languageListText(loadedForms.player.preferred_audio_languages),
        subtitles: languageListText(loadedForms.player.preferred_subtitle_languages)
      });
      if (ollamaModels.status === 'fulfilled') {
        setOllamaModelCatalog(ollamaModels.value);
      }
      if (playerStatus.status === 'fulfilled') {
        setPlayerRuntime(playerStatus.value);
      }
      const failed = requests.filter((request) => request.status === 'rejected');
      if (failed.length) {
        setStatuses((state) => ({
          ...state,
          page: { tone: 'error', message: `${failed.length} settings area${failed.length === 1 ? '' : 's'} could not be loaded.` }
        }));
      }
      setLoading(false);
    }
    loadSettings();
    return () => { cancelled = true; };
  }, []);

  function updateField(section, field, value) {
    editedFieldsRef.current.add(`${section}.${field}`);
    setForms((state) => ({
      ...state,
      [section]: { ...state[section], [field]: value }
    }));
  }

  function updatePlayerProvider(provider, field, value) {
    editedFieldsRef.current.add('player.providers');
    setForms((state) => ({
      ...state,
      player: {
        ...state.player,
        providers: {
          ...state.player.providers,
          [provider]: {
            ...state.player.providers[provider],
            [field]: value
          }
        }
      }
    }));
  }

  function updatePlayerShortcut(action, value) {
    editedFieldsRef.current.add('player.keyboard_shortcuts');
    setForms((state) => ({
      ...state,
      player: {
        ...state.player,
        keyboard_shortcuts: {
          ...state.player.keyboard_shortcuts,
          [action]: value
        }
      }
    }));
  }

  function updateOllamaModelChoice(value) {
    if (value === CUSTOM_OLLAMA_MODEL_VALUE) {
      setOllamaCustomModel(true);
      setOllamaExactModel('');
      return;
    }
    setOllamaCustomModel(false);
    updateField('ollama', 'model', value);
  }

  async function verifyExactOllamaModel() {
    const model = ollamaExactModel.trim();
    if (!model) {
      setCardStatus('ollama', 'error', 'Enter the exact Ollama cloud model name.', 'For Gemma, use gemma4:31b-cloud.');
      return;
    }
    if (!model.toLocaleLowerCase().endsWith('cloud')) {
      setCardStatus('ollama', 'error', 'That is not a cloud model name.', 'Ollama cloud model names end with the word cloud.');
      return;
    }

    setActionState('ollama-model-lookup', true);
    try {
      const data = await fetchJson(`/api/ollama/test?url=${encodeURIComponent(forms.ollama.url || '')}&model=${encodeURIComponent(model)}`);
      updateField('ollama', 'model', model);
      setOllamaCustomModel(false);
      setCardStatus('ollama', 'success', 'Cloud model verified and selected.', `${data.model} returned valid JSON in ${formatCount(data.elapsed_ms)} ms. Save Ollama to keep this choice.`);
    } catch (error) {
      setCardStatus('ollama', 'error', 'Ollama could not use that exact model.', error.message);
    } finally {
      setActionState('ollama-model-lookup', false);
    }
  }

  async function scanOllamaCloudAccess() {
    if (!forms.ollama.url?.trim()) {
      setCardStatus('ollama', 'error', 'Enter the Ollama URL before scanning cloud access.');
      return;
    }
    setActionState('ollama-model-scan', true);
    setCardStatus('ollama', 'neutral', 'Scanning Ollama cloud access.', 'CP is sending one minimal response request to each catalog model.');
    try {
      const catalog = await fetchJson('/api/ollama/models/scan', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: forms.ollama.url.trim() })
      });
      setOllamaModelCatalog(catalog);
      const scan = catalog.access_scan || {};
      setCardStatus(
        'ollama',
        scan.accessible_count ? 'success' : 'error',
        `${formatCount(scan.accessible_count || 0)} accessible cloud model${scan.accessible_count === 1 ? '' : 's'} found.`,
        `${formatCount(scan.blocked_count || 0)} subscription-blocked · ${formatCount(scan.unknown_count || 0)} could not be confirmed.`
      );
    } catch (error) {
      setCardStatus('ollama', 'error', 'Cloud access scan failed.', error.message);
    } finally {
      setActionState('ollama-model-scan', false);
    }
  }


  function updateLibraryDirectory(index, value) {
    editedFieldsRef.current.add('library.directory');
    editedFieldsRef.current.add('library.directories');
    setForms((state) => {
      const directories = [...(state.library.directories || [''])];
      directories[index] = value;
      return {
        ...state,
        library: {
          ...state.library,
          directory: directories.find((path) => path.trim()) || '',
          directories
        }
      };
    });
  }

  function addLibraryDirectory() {
    editedFieldsRef.current.add('library.directories');
    setForms((state) => ({
      ...state,
      library: {
        ...state.library,
        directories: [...(state.library.directories || ['']), '']
      }
    }));
  }

  function removeLibraryDirectory(index) {
    editedFieldsRef.current.add('library.directory');
    editedFieldsRef.current.add('library.directories');
    setForms((state) => {
      const current = state.library.directories || [''];
      const directories = current.filter((_, itemIndex) => itemIndex !== index);
      const nextDirectories = directories.length ? directories : [''];
      return {
        ...state,
        library: {
          ...state.library,
          directory: nextDirectories.find((path) => path.trim()) || '',
          directories: nextDirectories
        }
      };
    });
  }

  function setActionState(key, active) {
    setSaving((state) => ({ ...state, [key]: active }));
  }

  function setCardStatus(key, tone, message, detail = '') {
    setStatuses((state) => ({ ...state, [key]: { tone, message, detail } }));
  }

  async function saveLibrary(event) {
    event.preventDefault();
    setActionState('library-save', true);
    const directories = [...new Set((forms.library.directories || []).map((path) => path.trim()).filter(Boolean))];
    try {
      const data = await fetchJson('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ directories, show_adult_movies: Boolean(forms.library.showAdultMovies) })
      });
      const savedDirectories = data.directories && data.directories.length ? data.directories : [data.directory || ''];
      setForms((state) => ({ ...state, library: { directory: data.directory || savedDirectories[0] || '', directories: savedDirectories, showAdultMovies: data.show_adult_movies !== false } }));
      setCardStatus('library', 'success', 'Library locations saved.', `${savedDirectories.length} folder${savedDirectories.length === 1 ? '' : 's'} configured.`);
      notify('Library locations saved');
    } catch (error) {
      setCardStatus('library', 'error', 'Library locations not saved.', error.message);
    } finally {
      setActionState('library-save', false);
    }
  }

  async function saveAppData(event) {
    event.preventDefault();
    setActionState('appData-save', true);
    try {
      const data = await fetchJson('/api/app-data/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(forms.appData)
      });
      setForms((state) => ({ ...state, appData: { user_data_dir: data.user_data_dir || '', tmdb_cache_dir: data.tmdb_cache_dir || '' } }));
      window.dispatchEvent(new Event('cp-ratings-config-changed'));
      setCardStatus('appData', 'success', 'App data paths saved.', 'Folders are ready.');
      notify('App data paths saved');
    } catch (error) {
      setCardStatus('appData', 'error', 'App data paths not saved.', error.message);
    } finally {
      setActionState('appData-save', false);
    }
  }

  async function saveIntegration(service, overrides = {}) {
    const endpoints = {
      plex: '/api/plex/config',
      prowlarr: '/api/prowlarr/config',
      tmdb: '/api/tmdb/config',
      youtube: '/api/youtube/config',
      streaming: '/api/streaming/config',
      ollama: '/api/ollama/config'
    };
    const payloads = {
      plex: { url: forms.plex.url, token: forms.plex.token },
      prowlarr: {
        url: forms.prowlarr.url,
        key: forms.prowlarr.key,
        trusted_release_indexers: forms.prowlarr.trusted_release_indexers || [],
        download_default_quality: forms.prowlarr.download_default_quality || '1080p',
        ...overrides
      },
      tmdb: { key: forms.tmdb.key, include_adult: Boolean(forms.tmdb.includeAdult) },
      youtube: { key: forms.youtube.key, trailer_region: forms.youtube.trailerRegion || 'EG' },
      streaming: {
        enabled: Boolean(forms.streaming.enabled),
        label: forms.streaming.label,
        provider: forms.streaming.provider,
        url_template: forms.streaming.url_template,
        tv_url_template: forms.streaming.tv_url_template || '',
        tv_streamer_id: forms.streaming.tv_streamer_id
      },
      ollama: { url: forms.ollama.url, model: forms.ollama.model, candidate_limit: Number(forms.ollama.candidateLimit || 15) }
    };
    setActionState(`${service}-save`, true);
    try {
      const saved = await fetchJson(endpoints[service], {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payloads[service])
      });
      if (service === 'plex') window.dispatchEvent(new Event('cp-ratings-config-changed'));
      if (service === 'streaming') {
        setForms((state) => ({
          ...state,
          streaming: streamingForm(saved)
        }));
        onStreamingConfigChanged?.(saved);
      }
      if (service === 'prowlarr') {
        const config = await fetchJson('/api/prowlarr/config');
        const aiControlConfig = await fetchJson('/api/ai-control/config').catch(() => null);
        setForms((state) => ({
          ...state,
          prowlarr: {
            url: config.url || '',
            key: config.key || '',
            indexers: config.indexers || [],
            trusted_release_indexers: config.trusted_release_indexers || [],
            download_default_quality: config.download_default_quality || '1080p',
            ...downloadPolicyForm(config)
          },
          aiControl: aiControlConfig ? {
            ...state.aiControl,
            trusted_indexers: aiControlConfig.trusted_indexers || state.aiControl.trusted_indexers || [],
            trusted_indexers_configured: Boolean(aiControlConfig.trusted_indexers_configured),
            indexers: aiControlConfig.indexers || state.aiControl.indexers || []
          } : state.aiControl
        }));
      }
      if (service === 'youtube') {
        setForms((state) => ({
          ...state,
          youtube: {
            key: '',
            configured: Boolean(saved.configured),
            keyHint: saved.key_hint || '',
            trailerRegion: saved.trailer_region || 'EG'
          }
        }));
      }
      if (service === 'ollama') {
        setOllamaModelCatalog((current) => ({
          ...current,
          configured_model: forms.ollama.model
        }));
        setOllamaCustomModel(false);
      }
      const savedDetail = service === 'ollama' && saved.model_test
        ? `${saved.model_test.model} returned valid JSON in ${formatCount(saved.model_test.elapsed_ms)} ms.`
        : 'Run Test to verify the saved connection.';
      setCardStatus(service, 'success', `${serviceLabel(service)} settings saved.`, savedDetail);
      notify(`${serviceLabel(service)} settings saved`);
      return true;
    } catch (error) {
      setCardStatus(service, 'error', `${serviceLabel(service)} settings not saved.`, error.message);
      return false;
    } finally {
      setActionState(`${service}-save`, false);
    }
  }

  async function saveQbittorrent() {
    setActionState('qbittorrent-save', true);
    try {
      const config = await fetchJson('/api/qbittorrent/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          mode: forms.qbittorrent.mode,
          download_dir: forms.qbittorrent.download_dir || '',
          incomplete_dir: forms.qbittorrent.incomplete_dir || ''
        })
      });
      setTorrentHandlingConfig(config);
      setForms((state) => ({ ...state, qbittorrent: { ...state.qbittorrent, ...config } }));
      setCardStatus(
        'qbittorrent',
        config.download_dir_in_library ? 'success' : 'neutral',
        'qBittorrent settings saved.',
        config.download_dir_in_library
          ? `Completed movies move to ${config.effective_download_dir}.`
          : 'The completed folder is outside Cinema Paradiso libraries, so automatic metadata discovery is disabled.'
      );
      notify('qBittorrent settings saved');
    } catch (error) {
      setCardStatus('qbittorrent', 'error', 'qBittorrent settings not saved.', error.message);
    } finally {
      setActionState('qbittorrent-save', false);
    }
  }

  async function updateQbittorrent() {
    setActionState('qbittorrent-update', true);
    setCardStatus('qbittorrent', 'neutral', 'Updating portable qBittorrent.', 'Checking the latest official GitHub release.');
    try {
      const result = await fetchJson('/api/qbittorrent/update', { method: 'POST' });
      setTorrentHandlingConfig(result);
      setForms((state) => ({ ...state, qbittorrent: { ...state.qbittorrent, ...result } }));
      if (result.update_result === 'current') {
        setCardStatus('qbittorrent', 'success', 'qBittorrent is already current.', `Portable runtime ${result.version}.`);
        notify(`qBittorrent ${result.version} is already current`);
      } else {
        setCardStatus('qbittorrent', 'success', `qBittorrent updated to ${result.version}.`, 'The embedded WebUI restarted with the existing profile and downloads.');
        notify(`qBittorrent updated to ${result.version}`);
      }
    } catch (error) {
      setCardStatus('qbittorrent', 'error', 'qBittorrent update failed.', error.message);
      notify(`qBittorrent update failed: ${error.message}`, 'error');
    } finally {
      setActionState('qbittorrent-update', false);
    }
  }

  function selectIPTVProvider(providerId) {
    const provider = iptvProviders.find((item) => item.provider_id === providerId) || null;
    setSelectedIPTVProviderId(providerId);
    setAddingIPTVProvider(false);
    setForms((state) => ({ ...state, iptv: iptvProviderForm(provider) }));
    setRevealed((state) => ({ ...state, iptv: false }));
  }

  function addIPTVProvider() {
    setSelectedIPTVProviderId('');
    setAddingIPTVProvider(true);
    setForms((state) => ({ ...state, iptv: iptvProviderForm() }));
    setCardStatus('iptv', 'neutral', 'New IPTV provider.', 'Save & Test creates the provider before starting its first catalog sync.');
  }

  async function refreshIPTVProviders(preferredId = selectedIPTVProviderId) {
    const data = await iptvApi.providers();
    const providers = data.providers || [];
    const selected = providers.find((provider) => provider.provider_id === preferredId)
      || providers.find((provider) => provider.provider_id === data.last_selected_provider_id)
      || providers[0]
      || null;
    setIPTVProviders(providers);
    setSelectedIPTVProviderId(selected?.provider_id || '');
    setAddingIPTVProvider(false);
    setForms((state) => ({ ...state, iptv: iptvProviderForm(selected) }));
    return selected;
  }

  async function saveIPTV() {
    setActionState('iptv-save', true);
    let saved = null;
    const creating = addingIPTVProvider || !selectedIPTVProviderId;
    try {
      const payload = {
        name: forms.iptv.name,
        server_url: forms.iptv.server_url,
        username: forms.iptv.username,
        password: forms.iptv.password,
        allow_insecure_tls: Boolean(forms.iptv.allowInsecureTls)
      };
      saved = creating
        ? await iptvApi.createProvider(payload)
        : await iptvApi.updateProvider(selectedIPTVProviderId, payload);
      setSelectedIPTVProviderId(saved.provider_id);
      setAddingIPTVProvider(false);
      setIPTVProviders((state) => {
        const found = state.some((provider) => provider.provider_id === saved.provider_id);
        return found
          ? state.map((provider) => provider.provider_id === saved.provider_id ? saved : provider)
          : [...state, saved];
      });
      setForms((state) => ({ ...state, iptv: iptvProviderForm(saved) }));
    } catch (error) {
      setCardStatus('iptv', 'error', 'IPTV provider not saved.', error.message);
      setActionState('iptv-save', false);
      return false;
    }
    try {
      const connection = await iptvApi.test(saved.provider_id);
      if (creating) await iptvApi.sync(saved.provider_id);
      await refreshIPTVProviders(saved.provider_id);
      setCardStatus(
        'iptv',
        'success',
        `${saved.name} saved and connected.`,
        creating ? 'Authentication succeeded and the first catalog sync started.' : (connection.status ? `Account status: ${connection.status}.` : 'Xtream authentication succeeded.')
      );
      notify(`${saved.name} saved and connected`);
      return true;
    } catch (error) {
      await refreshIPTVProviders(saved.provider_id).catch(() => {});
      setCardStatus('iptv', 'error', `${saved.name} was saved, but authentication failed.`, error.message);
      return false;
    } finally {
      setActionState('iptv-save', false);
    }
  }

  async function savePlayer(event) {
    event.preventDefault();
    setActionState('player-save', true);
    const player = forms.player;
    try {
      const saved = await fetchJson('/api/player/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          mode: player.mode,
          preferred_audio_languages: parseLanguageListText(playerLanguageDrafts.audio),
          preferred_subtitle_languages: parseLanguageListText(playerLanguageDrafts.subtitles),
          prefer_forced_subtitles: Boolean(player.prefer_forced_subtitles),
          prefer_hearing_impaired_subtitles: Boolean(player.prefer_hearing_impaired_subtitles),
          resume_enabled: Boolean(player.resume_enabled),
          minimum_resume_seconds: Number(player.minimum_resume_seconds),
          completion_threshold: Number(player.completion_threshold),
          auto_mark_completed_watched: Boolean(player.auto_mark_completed_watched),
          hardware_decoding: player.hardware_decoding,
          hdr_handling: player.hdr_handling,
          tone_mapping: player.tone_mapping,
          audio_output: player.audio_output,
          audio_downmix: player.audio_downmix,
          audio_passthrough: player.audio_passthrough,
          subtitle_style: player.subtitle_style,
          subtitle_storage: player.subtitle_storage,
          auto_subtitle_search: Boolean(player.auto_subtitle_search),
          keyboard_shortcuts: player.keyboard_shortcuts,
          providers: {
            opensubtitles: {
              enabled: Boolean(player.providers.opensubtitles.enabled),
              authentication_mode: player.providers.opensubtitles.authentication_mode,
              username: player.providers.opensubtitles.username,
              api_key: player.providers.opensubtitles.api_key,
              password: player.providers.opensubtitles.password,
              clear_secrets: player.providers.opensubtitles.authentication_mode === 'api_key_only'
                ? ['username', 'password']
                : []
            },
            subdl: {
              enabled: Boolean(player.providers.subdl.enabled),
              api_key: player.providers.subdl.api_key
            }
          }
        })
      });
      setForms((state) => ({ ...state, player: playerForm(saved) }));
      setPlayerLanguageDrafts({
        audio: languageListText(saved.preferred_audio_languages),
        subtitles: languageListText(saved.preferred_subtitle_languages)
      });
      setCardStatus(
        'player',
        'success',
        'Local playback settings saved.',
        saved.mode === 'built_in'
          ? 'Local Library Play will use Cinema Paradiso Player after the core playback phase is installed.'
          : 'Local Library Play remains with the operating-system default player.'
      );
      notify('Local playback settings saved');
    } catch (error) {
      setCardStatus('player', 'error', 'Local playback settings not saved.', error.message);
    } finally {
      setActionState('player-save', false);
    }
  }

  async function verifyPlayer() {
    setActionState('player-verify', true);
    setCardStatus('player', 'neutral', 'Verifying native player files.', 'Checking the pinned manifest and every required SHA-256 hash.');
    try {
      const status = await fetchJson('/api/player/verify', { method: 'POST' });
      setPlayerRuntime(status);
      setCardStatus(
        'player',
        status.ready ? 'success' : 'error',
        status.ready ? 'Cinema Paradiso Player is ready.' : `Player runtime is ${status.state}.`,
        status.detail
      );
    } catch (error) {
      setCardStatus('player', 'error', 'Player verification failed.', error.message);
    } finally {
      setActionState('player-verify', false);
    }
  }

  async function resetPlayer() {
    if (!window.confirm('Reset all local playback preferences and remove saved subtitle-provider credentials?')) return;
    setActionState('player-reset', true);
    try {
      const saved = await fetchJson('/api/player/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reset: true })
      });
      setForms((state) => ({ ...state, player: playerForm(saved) }));
      setPlayerLanguageDrafts({
        audio: languageListText(saved.preferred_audio_languages),
        subtitles: languageListText(saved.preferred_subtitle_languages)
      });
      setCardStatus('player', 'success', 'Player preferences reset.', 'Operating-system default playback is active and provider credentials were removed.');
      notify('Player preferences reset');
    } catch (error) {
      setCardStatus('player', 'error', 'Player preferences not reset.', error.message);
    } finally {
      setActionState('player-reset', false);
    }
  }

  async function syncIPTV() {
    if (!selectedIPTVProviderId) return;
    setActionState('iptv-sync', true);
    try {
      await iptvApi.sync(selectedIPTVProviderId);
      setCardStatus('iptv', 'success', 'IPTV catalog sync started.', 'Live TV, movies, and series will replace the previous catalog together.');
      notify('IPTV catalog sync started');
    } catch (error) {
      setCardStatus('iptv', 'error', 'IPTV sync did not start.', error.message);
    } finally {
      setActionState('iptv-sync', false);
    }
  }

  async function removeIPTV() {
    const provider = iptvProviders.find((item) => item.provider_id === selectedIPTVProviderId);
    if (!provider) return;
    const confirmation = window.prompt(
      `Type "${provider.name}" to remove this provider and only its catalog, Favorites, lists, history, images, and playback data.`
    );
    if (confirmation !== provider.name) {
      if (confirmation !== null) setCardStatus('iptv', 'error', 'Provider not removed.', 'The provider name did not match exactly.');
      return;
    }
    setActionState('iptv-remove', true);
    try {
      await iptvApi.removeProvider(provider.provider_id, confirmation);
      const selected = await refreshIPTVProviders('');
      setCardStatus('iptv', 'success', `${provider.name} removed.`, selected ? `${selected.name} is now selected.` : 'No IPTV providers remain.');
      notify(`${provider.name} removed`);
    } catch (error) {
      setCardStatus('iptv', 'error', 'IPTV provider not removed.', error.message);
    } finally {
      setActionState('iptv-remove', false);
    }
  }

  async function saveAiControl(options = {}) {
    const includeTrusted = Boolean(options.includeTrusted);
    setActionState('ai-control-save', true);
    try {
      const payload = {
        enabled: Boolean(forms.aiControl.enabled),
        ollama_curated_lists: Boolean(forms.aiControl.ollama_curated_lists)
      };
      if (includeTrusted) {
        payload.trusted_indexers = options.selectedIds ?? forms.aiControl.trusted_indexers ?? [];
      }
      const data = await fetchJson('/api/ai-control/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      setForms((state) => ({
        ...state,
        aiControl: {
          enabled: data.enabled !== false,
          trusted_indexers: data.trusted_indexers || [],
          trusted_indexers_configured: Boolean(data.trusted_indexers_configured),
          ollama_curated_lists: Boolean(data.ollama_curated_lists),
          indexers: data.indexers || state.aiControl.indexers || []
        }
      }));
      setCardStatus('ai-control', 'success', 'AI Control settings saved.', 'The experimental command policy is updated.');
      notify('AI Control settings saved');
    } catch (error) {
      setCardStatus('ai-control', 'error', 'AI Control settings not saved.', error.message);
    } finally {
      setActionState('ai-control-save', false);
    }
  }

  async function testIntegration(service) {
    const urls = {
      plex: '/api/plex/test',
      prowlarr: '/api/prowlarr/test',
      tmdb: `/api/tmdb/test?key=${encodeURIComponent(forms.tmdb.key || '')}`,
      youtube: '/api/youtube/test',
      ollama: `/api/ollama/test?url=${encodeURIComponent(forms.ollama.url || '')}&model=${encodeURIComponent(forms.ollama.model || '')}`
    };
    setActionState(`${service}-test`, true);
    try {
      const data = await fetchJson(urls[service], service === 'youtube' ? {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: forms.youtube.key || '' })
      } : undefined);
      if (service === 'plex') {
        setCardStatus('plex', 'success', 'Plex connected.', `${formatCount(data.movie_libraries)} movie libraries found.`);
      } else if (service === 'prowlarr') {
        setCardStatus('prowlarr', 'success', 'Prowlarr connected.', `${formatCount(data.indexers)} indexers available.`);
      } else if (service === 'tmdb') {
        setCardStatus('tmdb', 'success', 'TMDB key is valid.', 'Discovery metadata is available.');
      } else if (service === 'youtube') {
        setCardStatus('youtube', 'success', 'YouTube key is valid.', 'Trailer channels and missing-trailer search are available.');
      } else {
        setCardStatus('ollama', 'success', 'Ollama model answered correctly.', `${data.model} returned valid JSON in ${formatCount(data.elapsed_ms)} ms.`);
      }
    } catch (error) {
      setCardStatus(service, 'error', `${serviceLabel(service)} test failed.`, error.message);
    } finally {
      setActionState(`${service}-test`, false);
    }
  }

  async function clearYouTubeKey() {
    setActionState('youtube-clear', true);
    try {
      const data = await fetchJson('/api/youtube/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ clear: true })
      });
      setForms((state) => ({
        ...state,
        youtube: {
          key: '',
          configured: false,
          keyHint: data.key_hint || '',
          trailerRegion: data.trailer_region || state.youtube.trailerRegion || 'EG'
        }
      }));
      setCardStatus('youtube', 'success', 'YouTube key removed.', 'Public 15-video channel feeds remain available.');
      notify('YouTube API key removed');
    } catch (error) {
      setCardStatus('youtube', 'error', 'YouTube key not removed.', error.message);
    } finally {
      setActionState('youtube-clear', false);
    }
  }

  async function runPlexAction(action) {
    const endpoint = action === 'sync' ? '/api/plex/sync' : '/api/plex/force-scan';
    const method = action === 'sync' ? 'GET' : 'POST';
    setActionState(`plex-${action}`, true);
    try {
      const data = await fetchJson(endpoint, { method });
      setCardStatus('plex', 'success', action === 'sync' ? 'Plex cache refreshed.' : 'Plex scan requested.', data.cached ? `${formatCount(data.cached)} files cached.` : 'Plex will refresh its movie sections.');
      notify(action === 'sync' ? 'Plex cache refreshed' : 'Plex scan requested');
    } catch (error) {
      setCardStatus('plex', 'error', action === 'sync' ? 'Plex cache refresh failed.' : 'Plex scan failed.', error.message);
    } finally {
      setActionState(`plex-${action}`, false);
    }
  }

  function trustedIndexerSummary() {
    const trustedIds = new Set((forms.prowlarr.trusted_release_indexers || []).map(String));
    if (!trustedIds.size) return 'None trusted';
    const names = (forms.prowlarr.indexers || [])
      .filter((indexer) => trustedIds.has(String(indexer.id)))
      .map((indexer) => indexer.name || `Indexer ${indexer.id}`);
    if (!names.length) return `${trustedIds.size} trusted`;
    if (names.length === 1) return `${names[0]} trusted`;
    if (names.length === 2) return `${names.join(', ')} trusted`;
    return `${names.length} trusted`;
  }

  function aiControlIndexerSummary() {
    const trustedIds = new Set((forms.aiControl.trusted_indexers || []).map(String));
    if (!trustedIds.size && !forms.aiControl.trusted_indexers_configured) return 'YTS/YIFY default';
    if (!trustedIds.size) return 'None trusted';
    const names = (forms.aiControl.indexers || [])
      .filter((indexer) => trustedIds.has(String(indexer.id)))
      .map((indexer) => indexer.name || `Indexer ${indexer.id}`);
    if (!names.length) return `${trustedIds.size} trusted`;
    if (names.length === 1) return `${names[0]} trusted`;
    if (names.length === 2) return `${names.join(', ')} trusted`;
    return `${names.length} trusted`;
  }

  const summary = [
    { key: 'library', label: 'Library roots', ready: (forms.library.directories || []).some((path) => path.trim()), tone: 'blue' },
    { key: 'player', label: 'Local playback', ready: forms.player.mode === 'os_default' || Boolean(playerRuntime.ready), tone: 'gold' },
    { key: 'plex', label: 'Plex', ready: Boolean(forms.plex.url && forms.plex.token), tone: 'cyan' },
    { key: 'prowlarr', label: 'Prowlarr', ready: Boolean(forms.prowlarr.url && forms.prowlarr.key), tone: 'gold' },
    { key: 'qbittorrent', label: 'qBittorrent', ready: forms.qbittorrent.mode === 'system' || Boolean(forms.qbittorrent.installed), tone: 'gold' },
    { key: 'tmdb', label: 'TMDB', ready: Boolean(forms.tmdb.key), tone: 'green' },
    { key: 'youtube', label: 'YouTube', ready: Boolean(forms.youtube.configured || forms.youtube.key), tone: 'red' },
    { key: 'streaming', label: 'Streaming', ready: Boolean(forms.streaming.enabled && forms.streaming.url_template), tone: 'green' },
    { key: 'iptv', label: 'IPTV', ready: iptvProviders.length > 0, tone: 'gold' },
    { key: 'ollama', label: 'Ollama', ready: Boolean(forms.ollama.url && forms.ollama.model), tone: 'violet' },
    { key: 'ai-control', label: 'AI Control', ready: Boolean(forms.aiControl.enabled), tone: 'violet' }
  ];
  const configuredCount = summary.filter((item) => item.ready).length;

  return (
    <section className="settings-workspace">
      <div className="library-header">
        <div>
          <p className="screen-kicker">System console</p>
          <h2>Settings</h2>
          <p>Configure the local archive root, app data folders, and optional integrations without mixing file cleanup into Movie View.</p>
        </div>
        <div className="settings-summary">
          <strong>{configuredCount} / {summary.length}</strong>
          <span>configured</span>
        </div>
      </div>

      <div className="settings-chip-row" aria-label="Configuration summary">
        {summary.map((item) => (
          <Badge kind="status" tone={item.ready ? 'owned' : 'warning'} key={item.key} className={cx('settings-chip', `settings-chip-${item.tone}`, item.ready ? 'settings-chip-ready' : 'settings-chip-missing')}>
            {item.ready ? <CheckCircle2 size={14} /> : <AlertTriangle size={14} />}
            {item.label}
            <small>{item.ready ? 'Ready' : 'Missing'}</small>
          </Badge>
        ))}
      </div>

      {loading ? (
        <div className="library-status">
          <Loader2 size={16} className="spin" />
          <span>Loading settings...</span>
        </div>
      ) : statuses.page ? (
        <SettingsInlineStatus status={statuses.page} />
      ) : null}

      <MetadataAuthorityPanel
        fetchJson={fetchJson}
        notify={notify}
        onReviewUnmatched={onReviewUnmatched}
        onReviewIdentities={onReviewIdentities}
      />

      <div className="settings-grid">
        <SettingsPanel as="form" onSubmit={saveLibrary}
          icon={Folder} title="Library Locations" label="Offline roots" text="Every folder is scanned as one merged archive for Library, Cleanup, duplicate detection, and Plex matching."
          feedback={<SettingsInlineStatus status={statuses.library} />}>
          <div className="library-location-list">
            {(forms.library.directories && forms.library.directories.length ? forms.library.directories : ['']).map((directory, index) => (
              <FormField className="library-location-field" key={`library-dir-${index}`}>
                <span>{index === 0 ? 'Primary movie folder' : `Movie folder ${index + 1}`}</span>
                <span className="library-location-input">
                  <Input value={directory || ''} onChange={(event) => updateLibraryDirectory(index, event.target.value)} placeholder="E:\\Movies" />
                  <button type="button" className="secret-toggle library-location-remove" onClick={() => removeLibraryDirectory(index)} disabled={(forms.library.directories || []).length <= 1} aria-label={`Remove movie folder ${index + 1}`}>
                    <X size={15} />
                  </button>
                </span>
              </FormField>
            ))}
          </div>
          <label className="settings-checkbox-field">
            <input
              type="checkbox"
              checked={forms.library.showAdultMovies !== false}
              onChange={(event) => updateField('library', 'showAdultMovies', event.target.checked)}
            />
            <span>
              <strong>Show adult movies in Movie View</strong>
              <small>File View and Cleanup still show every local file.</small>
            </span>
          </label>
          <DialogActions >
            <Button type="button"  onClick={addLibraryDirectory}>
              <CirclePlus size={15} /> Add location
            </Button>
            <Button variant="primary" type="submit"  disabled={saving['library-save']}>
              {saving['library-save'] ? <Loader2 size={15} className="spin" /> : <Save size={15} />} Save locations
            </Button>
          </DialogActions>
        </SettingsPanel>

        <SettingsPanel as="form" onSubmit={saveAppData}
          icon={Database} title="App Data" label="Local storage" text="User lists and edited collections live in data. TMDB cache can be rebuilt when needed."
          feedback={<SettingsInlineStatus status={statuses.appData} />}>
          <FormField >
            <span>User data folder</span>
            <Input value={forms.appData.user_data_dir || ''} onChange={(event) => updateField('appData', 'user_data_dir', event.target.value)} />
          </FormField>
          <FormField >
            <span>TMDB cache folder</span>
            <Input value={forms.appData.tmdb_cache_dir || ''} onChange={(event) => updateField('appData', 'tmdb_cache_dir', event.target.value)} />
          </FormField>
          <DialogActions >
            <Button variant="primary" type="submit"  disabled={saving['appData-save']}>
              {saving['appData-save'] ? <Loader2 size={15} className="spin" /> : <Save size={15} />} Save folders
            </Button>
          </DialogActions>
        </SettingsPanel>
      </div>

      <div className="settings-section-heading">
        <div>
          <h3>Local playback</h3>
          <p>Cinema Paradiso Player applies only to local Library files. IPTV and movie-card streaming keep their existing players.</p>
        </div>
      </div>

      <SettingsPanel as="form" className="player-settings-card" onSubmit={savePlayer}
          icon={MonitorPlay}
          title="Cinema Paradiso Player"
          label="Desktop local files"
          text="Choose the operating-system player or CP's pinned Qt/libmpv runtime, then configure resume, tracks, subtitles, audio, and keyboard behavior."
          feedback={<SettingsInlineStatus status={statuses.player} />}>

        <div className={cx('player-runtime-status', `player-runtime-${playerRuntime.state || 'missing'}`)}>
          <div>
            <strong>{playerRuntime.ready ? 'Ready' : (playerRuntime.state || 'missing')}</strong>
            <span>{playerRuntime.detail || 'Runtime status is unavailable.'}</span>
          </div>
          <dl>
            <div><dt>CP Player</dt><dd>{playerRuntime.player_version || 'Not installed'}</dd></div>
            <div><dt>libmpv</dt><dd>{playerRuntime.mpv_version || 'Not installed'}</dd></div>
            <div><dt>Qt</dt><dd>{playerRuntime.qt_version || 'Not installed'}</dd></div>
            <div><dt>Architecture</dt><dd>{playerRuntime.architecture || 'Not detected'}</dd></div>
          </dl>
          <small>{playerRuntime.os_fallback_available ? 'Operating-system fallback is available.' : 'Operating-system fallback is unavailable.'}</small>
          {(playerRuntime.notices || []).length > 0 && (
            <ul>
              {playerRuntime.notices.map((notice) => (
                <li key={`${notice.component}-${notice.spdx}`}>{notice.component}: {notice.spdx}</li>
              ))}
            </ul>
          )}
        </div>

        <div className="player-settings-columns">
          <section className="player-settings-group">
            <h4>Playback and resume</h4>
            <FormField >
              <span>Local Library playback mode</span>
              <Select value={forms.player.mode} onChange={(event) => updateField('player', 'mode', event.target.value)}>
                <option value="os_default">Operating-system default player</option>
                <option value="built_in">Cinema Paradiso Player</option>
              </Select>
            </FormField>
            <div className="settings-two-column">
              <FormField >
                <span>Minimum resume position (seconds)</span>
                <Input type="number" min="0" max="3600" value={forms.player.minimum_resume_seconds} onChange={(event) => updateField('player', 'minimum_resume_seconds', event.target.value)} />
              </FormField>
              <FormField >
                <span>Completion threshold (0.50–1.00)</span>
                <Input type="number" min="0.5" max="1" step="0.01" value={forms.player.completion_threshold} onChange={(event) => updateField('player', 'completion_threshold', event.target.value)} />
              </FormField>
            </div>
            <label className="settings-checkbox-field">
              <input type="checkbox" checked={forms.player.resume_enabled} onChange={(event) => updateField('player', 'resume_enabled', event.target.checked)} />
              <span><strong>Resume unfinished local movies</strong><small>Progress remains specific to the exact local file.</small></span>
            </label>
            <label className="settings-checkbox-field">
              <input type="checkbox" checked={forms.player.auto_mark_completed_watched} onChange={(event) => updateField('player', 'auto_mark_completed_watched', event.target.checked)} />
              <span><strong>Mark completed movies watched</strong><small>Uses Cinema Paradiso’s existing watched-state owner.</small></span>
            </label>
          </section>

          <section className="player-settings-group">
            <h4>Tracks and rendering</h4>
            <FormField >
              <span>Preferred audio languages, in order</span>
              <Input
                value={playerLanguageDrafts.audio}
                onChange={(event) => setPlayerLanguageDrafts((drafts) => ({ ...drafts, audio: event.target.value }))}
                placeholder="original, ar, en"
              />
            </FormField>
            <FormField >
              <span>Preferred subtitle languages, in order</span>
              <Input
                value={playerLanguageDrafts.subtitles}
                onChange={(event) => setPlayerLanguageDrafts((drafts) => ({ ...drafts, subtitles: event.target.value }))}
                placeholder="ar, en"
              />
            </FormField>
            <div className="settings-two-column">
              <FormField >
                <span>Hardware decoding</span>
                <Select value={forms.player.hardware_decoding} onChange={(event) => updateField('player', 'hardware_decoding', event.target.value)}>
                  <option value="safe_auto">Safe automatic</option>
                  <option value="off">Off</option>
                  <option value="advanced">Advanced</option>
                </Select>
              </FormField>
              <FormField >
                <span>HDR handling</span>
                <Select value={forms.player.hdr_handling} onChange={(event) => updateField('player', 'hdr_handling', event.target.value)}>
                  <option value="auto">Automatic</option>
                  <option value="off">Tone map to SDR</option>
                  <option value="passthrough">Display passthrough</option>
                </Select>
              </FormField>
              <FormField >
                <span>Tone mapping</span>
                <Select value={forms.player.tone_mapping} onChange={(event) => updateField('player', 'tone_mapping', event.target.value)}>
                  <option value="auto">Automatic</option>
                  <option value="bt.2446a">BT.2446A</option>
                  <option value="mobius">Mobius</option>
                  <option value="reinhard">Reinhard</option>
                  <option value="hable">Hable</option>
                </Select>
              </FormField>
            </div>
            <label className="settings-checkbox-field">
              <input type="checkbox" checked={forms.player.prefer_forced_subtitles} onChange={(event) => updateField('player', 'prefer_forced_subtitles', event.target.checked)} />
              <span><strong>Prefer forced subtitles</strong><small>Prioritize forced tracks when language ranking is otherwise equal.</small></span>
            </label>
            <label className="settings-checkbox-field">
              <input type="checkbox" checked={forms.player.prefer_hearing_impaired_subtitles} onChange={(event) => updateField('player', 'prefer_hearing_impaired_subtitles', event.target.checked)} />
              <span><strong>Prefer hearing-impaired subtitles</strong><small>Prioritize accessibility tracks when available.</small></span>
            </label>
          </section>

          <section className="player-settings-group">
            <h4>Audio and subtitle storage</h4>
            <FormField >
              <span>Audio output</span>
              <Input value={forms.player.audio_output} onChange={(event) => updateField('player', 'audio_output', event.target.value)} placeholder="auto" />
            </FormField>
            <FormField >
              <span>Audio channel layout</span>
              <Select value={forms.player.audio_downmix} onChange={(event) => updateField('player', 'audio_downmix', event.target.value)}>
                <option value="auto">Automatic</option>
                <option value="stereo">Downmix to stereo</option>
                <option value="5.1">Downmix to 5.1</option>
              </Select>
            </FormField>
            <FormField >
              <span>Audio passthrough codecs</span>
              <Input
                value={(forms.player.audio_passthrough || []).join(', ')}
                onChange={(event) => updateField('player', 'audio_passthrough', event.target.value.split(',').map((value) => value.trim()).filter(Boolean))}
                placeholder="ac3, eac3, dts, truehd"
              />
            </FormField>
            <FormField >
              <span>Subtitle font</span>
              <Input
                value={forms.player.subtitle_style.font}
                onChange={(event) => updateField('player', 'subtitle_style', { ...forms.player.subtitle_style, font: event.target.value })}
                placeholder="Segoe UI"
              />
            </FormField>
            <div className="settings-two-column">
              <FormField >
                <span>Subtitle size</span>
                <Input
                  type="number"
                  min="12"
                  max="120"
                  value={forms.player.subtitle_style.size}
                  onChange={(event) => updateField('player', 'subtitle_style', { ...forms.player.subtitle_style, size: Number(event.target.value) })}
                />
              </FormField>
              <FormField >
                <span>Subtitle vertical position</span>
                <Input
                  type="number"
                  min="0"
                  max="150"
                  value={forms.player.subtitle_style.position}
                  onChange={(event) => updateField('player', 'subtitle_style', { ...forms.player.subtitle_style, position: Number(event.target.value) })}
                />
              </FormField>
            </div>
            <div className="settings-two-column">
              <FormField >
                <span>Subtitle text color (AARRGGBB)</span>
                <Input
                  value={forms.player.subtitle_style.color}
                  onChange={(event) => updateField('player', 'subtitle_style', { ...forms.player.subtitle_style, color: event.target.value })}
                  placeholder="#FFFFFFFF"
                />
              </FormField>
              <FormField >
                <span>Subtitle border color (AARRGGBB)</span>
                <Input
                  value={forms.player.subtitle_style.border_color}
                  onChange={(event) => updateField('player', 'subtitle_style', { ...forms.player.subtitle_style, border_color: event.target.value })}
                  placeholder="#FF000000"
                />
              </FormField>
            </div>
            <div className="settings-two-column">
              <FormField >
                <span>Subtitle border size</span>
                <Input
                  type="number"
                  min="0"
                  max="10"
                  step="0.5"
                  value={forms.player.subtitle_style.border_size}
                  onChange={(event) => updateField('player', 'subtitle_style', { ...forms.player.subtitle_style, border_size: Number(event.target.value) })}
                />
              </FormField>
              <FormField >
                <span>Subtitle background (AARRGGBB)</span>
                <Input
                  value={forms.player.subtitle_style.background_color}
                  onChange={(event) => updateField('player', 'subtitle_style', { ...forms.player.subtitle_style, background_color: event.target.value })}
                  placeholder="#00000000"
                />
              </FormField>
            </div>
            <FormField >
              <span>Downloaded subtitle storage</span>
              <Select value={forms.player.subtitle_storage} onChange={(event) => updateField('player', 'subtitle_storage', event.target.value)}>
                <option value="cache">Cinema Paradiso cache</option>
                <option value="beside_movie">Beside the movie file</option>
              </Select>
            </FormField>
            <label className="settings-checkbox-field">
              <input type="checkbox" checked={forms.player.auto_subtitle_search} onChange={(event) => updateField('player', 'auto_subtitle_search', event.target.checked)} />
              <span><strong>Search providers automatically</strong><small>Disabled by default. Manual subtitle search remains available in the player.</small></span>
            </label>
          </section>

          <section className="player-settings-group">
            <h4>Subtitle providers</h4>
            <label className="settings-checkbox-field">
              <input type="checkbox" checked={forms.player.providers.opensubtitles.enabled} onChange={(event) => updatePlayerProvider('opensubtitles', 'enabled', event.target.checked)} />
              <span><strong>OpenSubtitles</strong><small>The API key identifies Cinema Paradiso. Choose explicitly whether downloads use the consumer key or an OpenSubtitles account.</small></span>
            </label>
            <FormField >
              <span>OpenSubtitles authentication</span>
              <Select
                value={forms.player.providers.opensubtitles.authentication_mode}
                onChange={(event) => updatePlayerProvider('opensubtitles', 'authentication_mode', event.target.value)}
              >
                <option value="api_key_only">API key only — consumer quota</option>
                <option value="account">OpenSubtitles account — personal quota</option>
              </Select>
              <small>
                {forms.player.providers.opensubtitles.authentication_mode === 'api_key_only'
                  ? 'No account login. Saving removes any stored OpenSubtitles username and password.'
                  : 'Uses your personal account allowance. Credentials stay in the backend and are never returned to this page.'}
              </small>
            </FormField>
            <SecretField
              label="OpenSubtitles username"
              value={forms.player.providers.opensubtitles.username}
              revealed={revealed.playerOpenSubtitlesUsername}
              onReveal={() => setRevealed((state) => ({ ...state, playerOpenSubtitlesUsername: !state.playerOpenSubtitlesUsername }))}
              onChange={(value) => updatePlayerProvider('opensubtitles', 'username', value)}
              disabled={forms.player.providers.opensubtitles.authentication_mode === 'api_key_only'}
              placeholder={forms.player.providers.opensubtitles.username_configured ? 'Saved — enter a value to replace' : 'Not configured'}
            />
            <SecretField
              label="OpenSubtitles API key"
              value={forms.player.providers.opensubtitles.api_key}
              revealed={revealed.playerOpenSubtitlesKey}
              onReveal={() => setRevealed((state) => ({ ...state, playerOpenSubtitlesKey: !state.playerOpenSubtitlesKey }))}
              onChange={(value) => updatePlayerProvider('opensubtitles', 'api_key', value)}
              placeholder={forms.player.providers.opensubtitles.api_key_configured ? 'Saved — enter a value to replace' : 'Not configured'}
            />
            <SecretField
              label="OpenSubtitles password"
              value={forms.player.providers.opensubtitles.password}
              revealed={revealed.playerOpenSubtitlesPassword}
              onReveal={() => setRevealed((state) => ({ ...state, playerOpenSubtitlesPassword: !state.playerOpenSubtitlesPassword }))}
              onChange={(value) => updatePlayerProvider('opensubtitles', 'password', value)}
              disabled={forms.player.providers.opensubtitles.authentication_mode === 'api_key_only'}
              placeholder={forms.player.providers.opensubtitles.password_configured ? 'Saved — enter a value to replace' : 'Not configured'}
            />
            <label className="settings-checkbox-field">
              <input type="checkbox" checked={forms.player.providers.subdl.enabled} onChange={(event) => updatePlayerProvider('subdl', 'enabled', event.target.checked)} />
              <span><strong>SubDL</strong><small>One provider failing will not block the other provider.</small></span>
            </label>
            <SecretField
              label="SubDL API key"
              value={forms.player.providers.subdl.api_key}
              revealed={revealed.playerSubdlKey}
              onReveal={() => setRevealed((state) => ({ ...state, playerSubdlKey: !state.playerSubdlKey }))}
              onChange={(value) => updatePlayerProvider('subdl', 'api_key', value)}
              placeholder={forms.player.providers.subdl.api_key_configured ? 'Saved — enter a value to replace' : 'Not configured'}
            />
          </section>
        </div>

        <details className="player-shortcuts">
          <summary>Keyboard shortcuts</summary>
          <p>Shortcuts are ignored while a text field is focused. Escape closes the active overlay or exits fullscreen.</p>
          <div>
            {Object.entries(forms.player.keyboard_shortcuts || {}).map(([action, shortcut]) => (
              <FormField  key={action}>
                <span>{playerShortcutLabel(action)}</span>
                <Input value={shortcut} onChange={(event) => updatePlayerShortcut(action, event.target.value)} />
              </FormField>
            ))}
          </div>
        </details>

        <div className="settings-action-grid">
          <Button variant="primary" type="submit"  disabled={saving['player-save']}>
            {saving['player-save'] ? <Loader2 size={15} className="spin" /> : <Save size={15} />} Save player
          </Button>
          <Button type="button" disabled={saving['player-verify'] || false} loading={saving['player-verify']} icon={ShieldCheck} label="Verify player" onClick={verifyPlayer} />
          <Button type="button" disabled={saving['player-reset'] || false} loading={saving['player-reset']} icon={RefreshCcw} label="Reset preferences" onClick={resetPlayer} />
        </div>
      </SettingsPanel>

      <div className="settings-section-heading">
        <div>
          <h3>Integrations</h3>
          <p>Save credentials first, then test the saved service connection.</p>
        </div>
      </div>

      <div className="settings-integration-grid">
        <IntegrationCard
          id="settings-plex"
          icon={Server}
          title="Plex"
          accent="cyan"
          status={statuses.plex}
          loading={saving}
          fields={(
            <>
              <FormField >
                <span>Plex URL</span>
                <Input value={forms.plex.url || ''} onChange={(event) => updateField('plex', 'url', event.target.value)} placeholder="http://localhost:32400" />
              </FormField>
              <SecretField
                label="Plex token"
                value={forms.plex.token || ''}
                revealed={revealed.plex}
                onReveal={() => setRevealed((state) => ({ ...state, plex: !state.plex }))}
                onChange={(value) => updateField('plex', 'token', value)}
              />
            </>
          )}
          actions={(
            <>
              <Button type="button" disabled={saving['plex-save'] || false} variant="primary" loading={saving['plex-save']} icon={Save} label="Save Plex" onClick={() => saveIntegration('plex')}  />
              <Button type="button" disabled={saving['plex-test'] || false} loading={saving['plex-test']} icon={PlugZap} label="Test saved" onClick={() => testIntegration('plex')} />
              <Button type="button" disabled={saving['plex-sync'] || false} loading={saving['plex-sync']} icon={RefreshCcw} label="Refresh Plex Cache" onClick={() => runPlexAction('sync')} />
              <Button type="button" disabled={saving['plex-scan'] || false} loading={saving['plex-scan']} icon={Radio} label="Force Plex Scan" onClick={() => runPlexAction('scan')} />
            </>
          )}
        />

        <IntegrationCard
          id="settings-prowlarr"
          icon={Search}
          title="Prowlarr"
          accent="gold"
          status={statuses.prowlarr}
          fields={(
            <>
              <FormField >
                <span>Prowlarr URL</span>
                <Input value={forms.prowlarr.url || ''} onChange={(event) => updateField('prowlarr', 'url', event.target.value)} placeholder="http://localhost:9696" />
              </FormField>
              <SecretField
                label="API key"
                value={forms.prowlarr.key || ''}
                revealed={revealed.prowlarr}
                onReveal={() => setRevealed((state) => ({ ...state, prowlarr: !state.prowlarr }))}
                onChange={(value) => updateField('prowlarr', 'key', value)}
              />
              <p className="trusted-indexer-summary">
                <span>Release watchlist trust</span>
                <strong>{trustedIndexerSummary()}</strong>
              </p>
              <div className="settings-subsection">
                <span className="settings-subsection-title">Automation defaults</span>
                <div className="settings-two-column">
                  <FormField >
                    <span>Default download quality</span>
                    <Select
                      value={forms.prowlarr.download_default_quality || '1080p'}
                      onChange={(event) => updateField('prowlarr', 'download_default_quality', event.target.value)}
                    >
                      <option value="1080p">1080p</option>
                      <option value="4K">4K</option>
                    </Select>
                  </FormField>
                  {['movie', 'tv'].map(domain => <FormField as="div"  key={domain}>
                    <span>{domain === 'movie' ? 'Movie trusted indexers' : 'TV trusted indexers'}</span>
                    <strong>{downloadIndexerSummary(forms.prowlarr, domain)}</strong>
                    <Button type="button"  disabled={loading} onClick={() => setDownloadIndexerDialog(domain)}>{loading ? 'Loading indexers…' : 'Select indexers'}</Button>
                  </FormField>)}
                  {forms.prowlarr.indexersError && <p role="alert">{forms.prowlarr.indexersError}</p>}
                </div>
              </div>
            </>
          )}
          actions={(
            <>
              <Button type="button" disabled={saving['prowlarr-save'] || false} variant="primary" loading={saving['prowlarr-save']} icon={Save} label="Save Prowlarr" onClick={() => saveIntegration('prowlarr')}  />
              <Button type="button" disabled={saving['prowlarr-test'] || false} loading={saving['prowlarr-test']} icon={PlugZap} label="Test saved" onClick={() => testIntegration('prowlarr')} />
              <Button type="button" disabled={false || false} loading={false} icon={ShieldCheck} label="Trusted indexers" onClick={() => setTrustedIndexerDialogOpen(true)} />
            </>
          )}
        />

        <IntegrationCard
          id="settings-ai-control"
          icon={Bot}
          title="AI Control Experimental"
          accent="violet"
          status={statuses['ai-control']}
          fields={(
            <>
              <label className="settings-checkbox-field">
                <input
                  type="checkbox"
                  checked={forms.aiControl.enabled !== false}
                  onChange={(event) => updateField('aiControl', 'enabled', event.target.checked)}
                />
                <span>
                  <strong>Enable AI Control</strong>
                  <small>Shows the experimental command workspace in the sidebar.</small>
                </span>
              </label>
              <p className="settings-runtime-detail">AI Control preserves every provider-available result through paged cards. Download quality is fixed to 1080p, qBittorrent owns queue limits, and delete uses Recycle Bin.</p>
              <label className="settings-checkbox-field">
                <input
                  type="checkbox"
                  checked={Boolean(forms.aiControl.ollama_curated_lists)}
                  onChange={(event) => updateField('aiControl', 'ollama_curated_lists', event.target.checked)}
                />
                <span>
                  <strong>Allow Ollama-curated lists</strong>
                  <small>Creative AI lists are not guaranteed factual. TMDB still confirms saved movie identities.</small>
                </span>
              </label>
              <p className="trusted-indexer-summary">
                <span>AI Control download trust</span>
                <strong>{aiControlIndexerSummary()}</strong>
                <small>YTS/YIFY default when no AI Control-specific selection is saved.</small>
              </p>
            </>
          )}
          actions={(
            <>
              <Button type="button" disabled={saving['ai-control-save'] || false} variant="primary" loading={saving['ai-control-save']} icon={Save} label="Save AI Control" onClick={() => saveAiControl()}  />
              <Button type="button" disabled={false || false} loading={false} icon={ShieldCheck} label="Trusted indexers" onClick={() => setAiControlIndexerDialogOpen(true)} />
            </>
          )}
        />

        <IntegrationCard
          id="settings-qbittorrent"
          icon={Download}
          title="qBittorrent"
          accent="gold"
          status={statuses.qbittorrent}
          fields={(
            <>
              <FormField >
                <span>Torrent handling</span>
                <Select value={forms.qbittorrent.mode || 'embedded'} onChange={(event) => updateField('qbittorrent', 'mode', event.target.value)}>
                  <option value="embedded">Embedded qBittorrent</option>
                  <option value="system">System default client</option>
                </Select>
              </FormField>
              <FormField >
                <span>Movie download folder</span>
                <Input
                  value={forms.qbittorrent.download_dir || ''}
                  onChange={(event) => updateField('qbittorrent', 'download_dir', event.target.value)}
                  placeholder="Uses the primary movie folder when empty"
                />
                <small>Resolved: {forms.qbittorrent.effective_download_dir || forms.library.directory || 'Not configured'}</small>
              </FormField>
              <FormField >
                <span>Incomplete downloads folder</span>
                <Input
                  value={forms.qbittorrent.incomplete_dir || ''}
                  onChange={(event) => updateField('qbittorrent', 'incomplete_dir', event.target.value)}
                  placeholder="Uses app data/qbittorrent/incomplete when empty"
                />
                <small>Resolved: {forms.qbittorrent.effective_incomplete_dir || 'Saved after configuration'}</small>
              </FormField>
              {forms.qbittorrent.download_dir_in_library === false ? (
                <p className="settings-path-warning"><AlertTriangle size={14} /> Completed movies outside library roots are not discovered automatically.</p>
              ) : null}
              {forms.qbittorrent.incomplete_dir_in_library ? (
                <p className="settings-path-warning"><AlertTriangle size={14} /> Incomplete downloads cannot be stored inside a movie library.</p>
              ) : null}
              <p className="settings-runtime-detail">
                {forms.qbittorrent.installed
                  ? `Portable qBittorrent ${forms.qbittorrent.version || 'runtime'} · ${forms.qbittorrent.running ? 'Running' : 'Stopped'}`
                  : forms.qbittorrent.supported === false
                    ? 'Portable qBittorrent is unavailable in this build.'
                    : 'The embedded portable qBittorrent runtime is missing.'}
              </p>
            </>
          )}
          actions={(
            <>
              <Button type="button" disabled={saving['qbittorrent-save'] || false} variant="primary" loading={saving['qbittorrent-save']} icon={Save} label="Save qBittorrent" onClick={saveQbittorrent}  />
              {forms.qbittorrent.installed && forms.qbittorrent.mode === 'embedded' ? (
                <Button type="button" disabled={saving['qbittorrent-update'] || false} loading={saving['qbittorrent-update']} icon={RefreshCcw} label="Update qBittorrent" onClick={updateQbittorrent} />
              ) : null}
              {forms.qbittorrent.installed ? (
                <Button type="button" disabled={false || false} loading={false} icon={ExternalLink} label="Open Downloads" onClick={() => window.location.assign('/downloads')} />
              ) : null}
            </>
          )}
        />

        <IntegrationCard
          id="settings-tmdb"
          icon={Clapperboard}
          title="TMDB"
          accent="green"
          status={statuses.tmdb}
          fields={(
            <>
              <SecretField
                label="TMDB API key"
                value={forms.tmdb.key || ''}
                revealed={revealed.tmdb}
                onReveal={() => setRevealed((state) => ({ ...state, tmdb: !state.tmdb }))}
                onChange={(value) => updateField('tmdb', 'key', value)}
              />
              <label className="settings-checkbox-field">
                <input
                  type="checkbox"
                  checked={Boolean(forms.tmdb.includeAdult)}
                  onChange={(event) => updateField('tmdb', 'includeAdult', event.target.checked)}
                />
                <span>
                  <strong>Include adult titles in metadata search</strong>
                  <small>Used for matching and Unmatched Metadata search, not normal Discover browsing.</small>
                </span>
              </label>
            </>
          )}
          actions={(
            <>
              <Button type="button" disabled={saving['tmdb-save'] || false} variant="primary" loading={saving['tmdb-save']} icon={Save} label="Save TMDB" onClick={() => saveIntegration('tmdb')}  />
              <Button type="button" disabled={saving['tmdb-test'] || false} loading={saving['tmdb-test']} icon={PlugZap} label="Test key" onClick={() => testIntegration('tmdb')} />
            </>
          )}
        />

        <IntegrationCard
          id="settings-youtube"
          icon={Youtube}
          title="YouTube Data API"
          accent="red"
          status={statuses.youtube}
          fields={(
            <>
              <SecretField
                label="YouTube API key"
                value={forms.youtube.key || ''}
                revealed={revealed.youtube}
                onReveal={() => setRevealed((state) => ({ ...state, youtube: !state.youtube }))}
                onChange={(value) => updateField('youtube', 'key', value)}
                placeholder={forms.youtube.configured ? `Saved key ${forms.youtube.keyHint}` : 'Paste a restricted YouTube Data API v3 key'}
              />
              <p className="settings-runtime-detail">
                {forms.youtube.configured
                  ? `A local key is configured${forms.youtube.keyHint ? ` (${forms.youtube.keyHint})` : ''}. The full value is never returned to this page.`
                  : 'Without a key, Home uses the public 15-video feeds and missing-trailer search stays unavailable.'}
              </p>
              <label className="settings-field">
                <span>Trailer availability country</span>
                <Input
                  value={forms.youtube.trailerRegion || 'EG'}
                  onChange={(event) => updateField('youtube', 'trailerRegion', event.target.value.toUpperCase().replace(/[^A-Z]/g, '').slice(0, 2))}
                  placeholder="EG"
                  maxLength={2}
                  autoComplete="country"
                  aria-describedby="youtube-trailer-region-help"
                />
                <small id="youtube-trailer-region-help">Two-letter country code used to avoid trailers YouTube blocks there. Egypt is EG.</small>
              </label>
            </>
          )}
          actions={(
            <>
              <Button type="button" disabled={saving['youtube-save'] || false} variant="primary" loading={saving['youtube-save']} icon={Save} label="Save YouTube" onClick={() => saveIntegration('youtube')}  />
              <Button type="button" disabled={saving['youtube-test'] || false} loading={saving['youtube-test']} icon={PlugZap} label="Test key" onClick={() => testIntegration('youtube')} />
              {forms.youtube.configured ? (
                <Button type="button" disabled={saving['youtube-clear'] || false} loading={saving['youtube-clear']} icon={Trash2} label="Clear key" onClick={clearYouTubeKey} />
              ) : null}
            </>
          )}
        />

        <IntegrationCard
          id="settings-streaming"
          icon={MonitorPlay}
          title="Streaming Link"
          accent="green"
          status={statuses.streaming}
          fields={(
            <>
              <label className="settings-checkbox-field">
                <input
                  type="checkbox"
                  checked={forms.streaming.enabled !== false}
                  onChange={(event) => updateField('streaming', 'enabled', event.target.checked)}
                />
                <span>
                  <strong>Enable Stream buttons</strong>
                  <small>When disabled, Stream is hidden for movies and TV episodes.</small>
                </span>
              </label>
              <FormField >
                <span>Button label</span>
                <Input value={forms.streaming.label || ''} onChange={(event) => updateField('streaming', 'label', event.target.value)} placeholder="Stream" />
              </FormField>
              <FormField >
                <span>Streaming provider</span>
                <Select
                  className="dialog-input"
                  aria-label="Streaming provider"
                  value={forms.streaming.provider}
                  onChange={(event) => {
                    const provider = event.target.value;
                    const preset = forms.streaming.providers.find((option) => option.id === provider);
                    const legacy = forms.streaming.streamers.find(option => option.legacy);
                    setForms((state) => ({
                      ...state,
                      streaming: {
                        ...state.streaming,
                        provider,
                        ...(preset ? { url_template: preset.url_template, tv_url_template: preset.tv_url_template }
                          : legacy ? { url_template: legacy.movie?.template || '', tv_url_template: legacy.tv?.template || '' } : {})
                      }
                    }));
                  }}
                >
                  {forms.streaming.providers.map((option) => (
                    <option key={option.id} value={option.id}>{option.label}{option.id === 'streamimdb' ? ' (default)' : ''}</option>
                  ))}
                  <option value="custom">Custom URL</option>
                </Select>
                <small>Default for movies and TV episodes. Save Streaming to apply your choice.</small>
              </FormField>
              <FormField >
                <span>URL template</span>
                <Input aria-label="URL template" readOnly={forms.streaming.provider !== 'custom'} value={forms.streaming.url_template || ''} onChange={(event) => updateField('streaming', 'url_template', event.target.value)} placeholder="https://streamimdb.ru/embed/movie/{tmdb_id}" />
                <small>Use {'{tmdb_id}'} or {'{imdb_id}'} where the provider expects the movie ID. Example: https://streamimdb.ru/embed/movie/{'{tmdb_id}'}.</small>
                <small>If you use {'{imdb_id}'}, CP resolves it from TMDB first.</small>
              </FormField>
            <FormField >TV episode URL template
              <Input aria-label="TV episode URL template" readOnly={forms.streaming.provider !== 'custom'} value={forms.streaming.tv_url_template || ''} onChange={(event) => updateField('streaming', 'tv_url_template', event.target.value)} placeholder="https://example.com/tv/{tmdb_id}/{season_number}/{episode_number}" />
              <small>Uses the TV TMDB ID and exact season and episode. Opening a link does not mark watched.</small>
            </FormField>
            <StreamerSettings streamers={forms.streaming.streamers} tvStreamerId={forms.streaming.tv_streamer_id}
              onTvStreamerChange={id => updateField('streaming', 'tv_streamer_id', id)}
              disabled={Boolean(saving['streaming-save'] || saving['streamer-save'])}
              onPending={pending => setActionState('streamer-save', pending)}
              onSaved={saved => {
                setForms(state => ({
                  ...state,
                  streaming: {
                    ...state.streaming,
                    streamers: saved.streamers,
                    tv_streamer_id: saved.streamers.some(streamer => streamer.tv && streamer.id === state.streaming.tv_streamer_id)
                      ? state.streaming.tv_streamer_id : ''
                  }
                }));
                onStreamingConfigChanged?.(saved);
              }} />
            </>
          )}
          actions={(
            <Button type="button" disabled={Boolean(saving['streaming-save'] || saving['streamer-save'])} variant="primary" loading={saving['streaming-save']} icon={Save} label="Save Streaming" onClick={() => saveIntegration('streaming')}  />
          )}
        />

        <TVSettings notify={notify} />
        <AcquisitionProfiles notify={notify} />

        <SettingsPanel ref={iptvPanel} id="settings-iptv" className="integration-gold settings-iptv-providers"
          icon={Radio} title="IPTV Providers" label="Integration" text={`${iptvProviders.length} configured Xtream provider${iptvProviders.length === 1 ? '' : 's'}, each with isolated data.`}
          feedback={<SettingsInlineStatus status={statuses.iptv} />}>
          <div className="settings-iptv-heading">
            <Button type="button"  onClick={addIPTVProvider}><CirclePlus size={15} /> Add</Button>
          </div>
          <div className="settings-provider-manager">
            <aside className="settings-provider-rail" aria-label="IPTV providers">
              {iptvProviders.map((provider) => (
                <button
                  type="button"
                  key={provider.provider_id}
                  className={selectedIPTVProviderId === provider.provider_id && !addingIPTVProvider ? 'is-active' : ''}
                  onClick={() => selectIPTVProvider(provider.provider_id)}
                >
                  <strong>{provider.name}</strong>
                  <span>{provider.sync?.state === 'running' ? 'Syncing' : provider.configured ? 'Ready' : 'Needs credentials'}</span>
                  <small>{formatCount(provider.counts?.live)} / {formatCount(provider.counts?.movie)} / {formatCount(provider.counts?.series)}</small>
                </button>
              ))}
              {!iptvProviders.length ? <p>No providers configured.</p> : null}
            </aside>
            <div className="settings-provider-editor">
              <FormField >
                <span>Display name</span>
                <Input value={forms.iptv.name || ''} onChange={(event) => updateField('iptv', 'name', event.target.value)} placeholder="Provider name" />
              </FormField>
              <FormField >
                <span>Xtream server URL</span>
                <Input value={forms.iptv.server_url || ''} onChange={(event) => updateField('iptv', 'server_url', event.target.value)} placeholder="https://provider.example:2096" />
              </FormField>
              <FormField >
                <span>Username</span>
                <Input value={forms.iptv.username || ''} onChange={(event) => updateField('iptv', 'username', event.target.value)} placeholder={forms.iptv.usernameHint || 'Xtream username'} autoComplete="off" />
                {forms.iptv.usernameHint ? <small>Saved account: {forms.iptv.usernameHint}. Leave blank to keep it.</small> : null}
              </FormField>
              <SecretField
                label="Password"
                value={forms.iptv.password || ''}
                revealed={revealed.iptv}
                onReveal={() => setRevealed((state) => ({ ...state, iptv: !state.iptv }))}
                onChange={(value) => updateField('iptv', 'password', value)}
              />
              <label className="settings-checkbox-field">
                <input
                  type="checkbox"
                  checked={Boolean(forms.iptv.allowInsecureTls)}
                  onChange={(event) => updateField('iptv', 'allowInsecureTls', event.target.checked)}
                />
                <span>
                  <strong>Allow invalid provider TLS certificate</strong>
                  <small>Required only when this provider uses a self-signed or expired HTTPS certificate.</small>
                </span>
              </label>
              <p className="settings-runtime-detail">
                {forms.iptv.configured
                  ? `${formatCount(forms.iptv.counts.live)} channels · ${formatCount(forms.iptv.counts.movie)} movies · ${formatCount(forms.iptv.counts.series)} series`
                  : addingIPTVProvider ? 'Save & Test authenticates before starting the first sync.' : 'Select a provider or add one.'}
              </p>
              <p className="settings-runtime-detail">
                Integrated playback: {forms.iptv.ffmpegAvailable ? 'FFmpeg ready' : 'FFmpeg not found on this machine'}
              </p>
              <div className="settings-action-grid">
                <Button type="button" disabled={saving['iptv-save'] || !forms.iptv.name || !forms.iptv.server_url} variant="primary" loading={saving['iptv-save']} icon={Save} label="Save & Test" onClick={saveIPTV}   />
                <Button type="button" disabled={saving['iptv-sync'] || !selectedIPTVProviderId || addingIPTVProvider} loading={saving['iptv-sync']} icon={RefreshCcw} label="Sync" onClick={syncIPTV}  />
                <Button type="button" disabled={saving['iptv-remove'] || !selectedIPTVProviderId || addingIPTVProvider} loading={saving['iptv-remove']} icon={Trash2} label="Remove" onClick={removeIPTV}  />
              </div>
            </div>
          </div>
          <IPTVMetadataSettings notify={notify} active={active} />
        </SettingsPanel>

        <ChatGPTSettings Card={IntegrationCard} notify={notify} />

        <IntegrationCard
          id="settings-ollama"
          icon={Bot}
          title="Ollama"
          accent="violet"
          status={statuses.ollama}
          fields={(
            <>
              <FormField >
                <span>Ollama URL</span>
                <Input value={forms.ollama.url || ''} onChange={(event) => updateField('ollama', 'url', event.target.value)} placeholder="http://localhost:11434" />
              </FormField>
              <FormField >
                <span>Model</span>
                <Select
                  aria-label="Ollama model"
                  value={ollamaCustomModel ? CUSTOM_OLLAMA_MODEL_VALUE : (forms.ollama.model || '')}
                  onChange={(event) => updateOllamaModelChoice(event.target.value)}
                >
                  {!forms.ollama.model && <option value="">Choose a model</option>}
                  {ollamaModelGroups.current && (
                    <option value={ollamaModelGroups.current.model}>{ollamaModelGroups.current.model} — Current model</option>
                  )}
                  {ollamaModelGroups.selected && (
                    <option value={ollamaModelGroups.selected.model}>{ollamaModelGroups.selected.model} — Verified selection</option>
                  )}
                  <optgroup label={ollamaModelGroups.accessScan ? 'Accessible cloud models' : 'Cloud catalog (not access-tested)'}>
                    {ollamaModelGroups.cloud.length ? ollamaModelGroups.cloud.map((item) => (
                      <option key={item.model} value={item.model}>
                        {item.model}{item.requiredPlan ? ` — ${item.requiredPlan === 'free' ? 'Free' : item.requiredPlan}` : ''}
                      </option>
                    )) : <option disabled>{ollamaModelGroups.accessScan ? 'No accessible cloud models found' : 'No cloud models reported'}</option>}
                  </optgroup>
                  {ollamaModelGroups.local.length ? (
                    <optgroup label="Local models">
                      {ollamaModelGroups.local.map((item) => (
                        <option key={item.model} value={item.model}>{item.model}</option>
                      ))}
                    </optgroup>
                  ) : null}
                  <option value={CUSTOM_OLLAMA_MODEL_VALUE}>Find an exact cloud model…</option>
                </Select>
                {ollamaCustomModel ? (
                  <span className="ollama-model-lookup">
                    <Input
                      aria-label="Exact Ollama cloud model"
                      value={ollamaExactModel}
                      onChange={(event) => setOllamaExactModel(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter') {
                          event.preventDefault();
                          verifyExactOllamaModel();
                        }
                      }}
                      placeholder="For example: gemma4:31b-cloud"
                      autoFocus
                    />
                    <Button type="button" disabled={saving['ollama-model-lookup'] || false}
                      loading={saving['ollama-model-lookup']}
                      icon={Search}
                      label="Verify & use"
                      onClick={verifyExactOllamaModel}
                    />
                  </span>
                ) : null}
                <small>CP loads Ollama's complete cloud catalog. Scan Cloud Access sends one minimal request per cloud model, then keeps only models your current account can use. Accessible does not necessarily mean permanently free.</small>
                {ollamaModelCatalog.access_scan ? (
                  <small>
                    Last scan: {formatCount(ollamaModelCatalog.access_scan.accessible_count || 0)} accessible of {formatCount(ollamaModelCatalog.access_scan.catalog_count || 0)} · {formatCount(ollamaModelCatalog.access_scan.blocked_count || 0)} subscription-blocked · {formatCount(ollamaModelCatalog.access_scan.unknown_count || 0)} unknown
                  </small>
                ) : null}
                {(ollamaModelCatalog.warnings || []).length ? (
                  <small>Model list warning: {ollamaModelCatalog.warnings.join(' ')}</small>
                ) : null}
              </FormField>
              <FormField >
                <span>AI candidate limit</span>
                <Input
                  type="number"
                  min="1"
                  max="50"
                  step="1"
                  value={forms.ollama.candidateLimit || 15}
                  onChange={(event) => updateField('ollama', 'candidateLimit', event.target.value)}
                />
                <small>CP asks Ollama for this many candidates, then validates them with TMDB. Final results may be fewer after duplicates, TV entries, or unresolved titles are removed. Allowed range: 1-50.</small>
              </FormField>
            </>
          )}
          actions={(
            <>
              <Button type="button" disabled={saving['ollama-save'] || false} variant="primary" loading={saving['ollama-save']} icon={Save} label="Save Ollama" onClick={() => saveIntegration('ollama')}  />
              <Button type="button" disabled={saving['ollama-model-scan'] || false} loading={saving['ollama-model-scan']} icon={RefreshCcw} label="Scan Cloud Access" onClick={scanOllamaCloudAccess} />
              <Button type="button" disabled={saving['ollama-test'] || false} loading={saving['ollama-test']} icon={PlugZap} label="Test Model" onClick={() => testIntegration('ollama')} />
            </>
          )}
        />
      </div>
      {downloadIndexerDialog && <TrustedIndexerDialog
        key={downloadIndexerDialog}
        title={downloadIndexerDialog === 'movie' ? 'Movie trusted indexers' : 'TV trusted indexers'}
        description="Only selected enabled sources may supply automatic downloads. Manual review can search all enabled sources; validation still applies."
        indexers={forms.prowlarr.indexers || []}
        loadError={forms.prowlarr.indexersError}
        selectedIds={forms.prowlarr[downloadIndexerDialog === 'movie' ? 'movieDownloadIds' : 'tvDownloadIds'] || []}
        onSave={ids => saveIntegration('prowlarr', {[downloadIndexerDialog === 'movie' ? 'download_trusted_indexers' : 'tv_download_trusted_indexers']: ids})}
        onClose={() => setDownloadIndexerDialog(null)} />}
      {trustedIndexerDialogOpen && <TrustedIndexerDialog title="Trusted release watchlist indexers"
        description="Only selected indexers can mark followed movies as Available. Normal Discover and torrent search still use Prowlarr normally."
        indexers={forms.prowlarr.indexers || []} selectedIds={forms.prowlarr.trusted_release_indexers || []}
        onSave={ids => saveIntegration('prowlarr', {trusted_release_indexers: ids})} onClose={() => setTrustedIndexerDialogOpen(false)} />}
      {aiControlIndexerDialogOpen && <TrustedIndexerDialog title="AI Control trusted indexers"
        description="Only selected indexers are used when AI Control plans downloads. YTS/YIFY is the default when no AI-specific selection is saved."
        defaultSourceDescription="Default AI Control download source."
        indexers={forms.aiControl.indexers || []} selectedIds={forms.aiControl.trusted_indexers || []}
        onSave={ids => saveAiControl({includeTrusted: true, selectedIds: ids})} onClose={() => setAiControlIndexerDialogOpen(false)} />}
    </section>
  );
}

function downloadPolicyForm(config) {
  return {movieDownloadIds: config.download_trusted_indexers_configured ? config.download_trusted_indexers || [] : config.effective_download_trusted_indexers || [],
    tvDownloadIds: config.tv_download_trusted_indexers || [],
    indexersError: config.indexers_error || '',
    download_indexer_mode: config.download_indexer_mode};
}
function downloadIndexerSummary(config, domain) {
  const ids = config[domain === 'movie' ? 'movieDownloadIds' : 'tvDownloadIds'] || [];
  return ids.length ? ids.map(id => config.indexers?.find(ix => String(ix.id) === id)?.name || `Unavailable indexer ${id}`).join(', ') : 'No trusted indexers selected';
}
function TrustedIndexerDialog({ title, description, indexers, selectedIds, loadError, defaultSourceDescription, onSave, onClose }) {
  const [draft, setDraft] = useState(() => [...selectedIds]);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const panel = useRef(null);
  const current = useRef({busy, onClose}); current.current = {busy, onClose};
  useEffect(() => {
    const previous = document.activeElement; panel.current?.querySelector('button')?.focus();
    const close = event => {
      if (event.key === 'Escape' && !current.current.busy) current.current.onClose();
      if (event.key === 'Tab') {
        const controls = Array.from(panel.current?.querySelectorAll('button:not(:disabled), input:not(:disabled)') || []);
        const first = controls[0], last = controls[controls.length - 1];
        if (!first) { event.preventDefault(); return; }
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    };
    document.addEventListener('keydown', close);
    return () => { document.removeEventListener('keydown', close); previous?.focus(); };
  }, []);
  const unavailable = draft.filter(id => !indexers.some(ix => String(ix.id) === id));
  const toggle = (id, checked) => setDraft(values => checked ? [...values, id] : values.filter(value => value !== id));
  async function save() {
    setBusy(true); setError('');
    try { if (await onSave(draft)) onClose(); else setError('Selection was not saved. Review the connection or unavailable indexers and retry.'); }
    catch (cause) { setError(cause.message); } finally { setBusy(false); }
  }
  return <div className="modal-backdrop trusted-indexer-backdrop" role="presentation" onClick={() => !busy && onClose()}>
    <DialogShell ref={panel} className="small-dialog trusted-indexer-dialog" role="dialog" aria-modal="true" aria-label={title} onClick={event => event.stopPropagation()}>
      <DialogHeader as="header" ><div><p className="screen-kicker">Prowlarr</p><h2>{title}</h2></div><Button size="icon" type="button"  disabled={busy} onClick={onClose} aria-label={`Close ${title}`}><X size={20}/></Button></DialogHeader>
      <p className="trusted-indexer-detail">{description}</p>
      {error && <p role="alert">{error}</p>}
      {loadError && <p role="alert">{loadError}</p>}
      <div className="settings-checkbox-group trusted-indexer-list">
        {indexers.map(indexer => <label className="settings-checkbox-field" key={indexer.id}><input type="checkbox" disabled={busy} checked={draft.includes(String(indexer.id))} onChange={event => toggle(String(indexer.id), event.target.checked)}/><span><strong>{indexer.name || `Indexer ${indexer.id}`}</strong>{defaultSourceDescription && /yts|yify/i.test(indexer.name || '') && <small>{defaultSourceDescription}</small>}</span></label>)}
        {unavailable.map(id => <label className="settings-checkbox-field" key={id}><input type="checkbox" disabled={busy} checked onChange={() => toggle(id, false)}/><span>Unavailable indexer {id} — remove or restore it before saving</span></label>)}
        {!indexers.length && <p className="settings-empty-note">Save and test Prowlarr to load enabled indexers.</p>}
        {!draft.length && <p className="settings-empty-note">No trusted indexers selected.</p>}
      </div>
      <DialogActions ><Button type="button"  disabled={busy} onClick={onClose}>Cancel</Button><Button variant="primary" type="button"  disabled={busy} onClick={save}>{busy ? <Loader2 size={15} className="spin"/> : <Save size={15}/>} Save trusted indexers</Button></DialogActions>
    </DialogShell>
  </div>;
}

function serviceLabel(service) {
  return {
    plex: 'Plex',
    prowlarr: 'Prowlarr',
    tmdb: 'TMDB',
    youtube: 'YouTube',
    streaming: 'Streaming',
    ollama: 'Ollama'
  }[service] || service;
}

function playerShortcutLabel(action) {
  return action
    .split('_')
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

function SettingsInlineStatus({ status }) {
  if (!status) return null;
  const Icon = status.tone === 'error' ? AlertTriangle : CheckCircle2;
  return (
    <p className={cx('settings-inline-status', `settings-inline-${status.tone || 'neutral'}`)}>
      <Icon size={15} />
      <span>{status.message}</span>
      {status.detail && <small>{status.detail}</small>}
    </p>
  );
}

function IntegrationCard({ id, icon, title, accent, status, fields, actions }) {
  return (
    <SettingsPanel id={id} className={`integration-${accent}`}
      icon={icon} title={title} label="Integration" text={integrationText(title)}
      feedback={<SettingsInlineStatus status={status} />}>
      <div className="settings-field-stack">
        {fields}
      </div>
      <div className="settings-action-grid">
        {actions}
      </div>
    </SettingsPanel>
  );
}

function streamingForm(config) {
  return {
    enabled: config.enabled !== false,
    label: config.label || 'Stream',
    provider: config.provider || 'custom',
    providers: config.providers || [],
    streamers: config.streamers || [],
    tv_streamer_id: config.tv_streamer_id || '',
    url_template: config.url_template || '',
    tv_url_template: config.default_tv_url_template ?? config.tv_url_template ?? ''
  };
}

function integrationText(title) {
  return {
    Plex: 'Read-only Plex cache and Plex server scan controls.',
    Prowlarr: 'Source search for upgrades and torrent lookup.',
    qBittorrent: 'Portable downloads powered by the original qBittorrent WebUI.',
    TMDB: 'Posters, plots, cast, discovery lists, and trailers.',
    'YouTube Data API': 'Long multi-channel trailer feeds and on-demand fallback search for missing movie trailers.',
    'Streaming Link': 'Add streamers and choose where to open movies and TV episodes.',
    'IPTV Provider': 'Separate Xtream catalog and integrated local playback.',
    Ollama: 'AI recommendations and interpretation through your selected Ollama model.',
    'AI Provider & ChatGPT': 'Choose the provider for AI features and connect your ChatGPT plan.'
  }[title] || '';
}

function SecretField({ label, value, revealed, onReveal, onChange, placeholder = '', disabled = false }) {
  return (
    <FormField as="div" className="secret-field">
      <span>{label}</span>
      <span className="secret-input-wrap">
        <Input aria-label={label} type={revealed ? 'text' : 'password'} value={value} onChange={(event) => onChange(event.target.value)} autoComplete="off" placeholder={placeholder} disabled={disabled} />
        <button type="button" className="secret-toggle" onClick={onReveal} aria-label={revealed ? `Hide ${label}` : `Reveal ${label}`} disabled={disabled}>
          {revealed ? <EyeOff size={15} /> : <Eye size={15} />}
        </button>
      </span>
    </FormField>
  );
}
