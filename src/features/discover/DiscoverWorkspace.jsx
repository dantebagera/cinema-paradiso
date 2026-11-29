import { useIndexerBrowse } from './useIndexerBrowse.js';
import IconChoicePicker from '../../components/ui/IconChoicePicker.jsx';
import { indexerLogos } from './indexerLogos.js';
import SectionTabs, { SectionTab } from '../../components/ui/SectionTabs.jsx';
import WorkspaceEmptyState from '../../components/WorkspaceEmptyState.jsx';
import Button, { StreamButton } from '../../components/ui/Button.jsx';
import { Input, Textarea, Select } from '../../components/ui/FormField.jsx';
import useIPTVMovieAvailability from '../../hooks/useIPTVMovieAvailability.js';
import IPTVAvailabilityBadge from '../../components/IPTVAvailabilityBadge.jsx';
import CatalogMetadataFilters from '../../components/CatalogMetadataFilters.jsx';
import { useAIProvider } from '../ai/AIProviderContext.jsx';
import useAIJob from '../ai/useAIJob.js';
import AIJobStatus from '../ai/AIJobStatus.jsx';
import { exactCount, formatExactCount, jobIsRunning, openAIReview } from '../ai/aiClient.js';
import { pickAction } from '../ai/pickStatus.js';
import { movieGenres as discoverGenres, catalogCountries as discoverCountries } from '../../utils/catalogFilterOptions.js';
import SearchField from '../search/SearchField.jsx';
import SearchModeSelect from '../search/SearchModeSelect.jsx';
import WorkspaceControls from '../../components/WorkspaceControls.jsx';
import WorkspaceChrome from '../../components/WorkspaceChrome.jsx';
import WorkspaceSelectionBar from '../../components/WorkspaceSelectionBar.jsx';
import {
  AlertTriangle, Bot, CheckCircle2, CirclePlus, Compass, Film, Loader2,
  LayoutGrid, Layers, LockKeyhole, MonitorPlay, Play, Radio, RefreshCcw, Search, Star, Wand2, X
} from 'lucide-react';
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { restoreWorkspaceScroll } from '../../components/movie-card/expandedCardViewport.js';
import { fetchJson } from '../../api/client.js';
import { buildPersonAwardsContext } from '../../api/movieAwards.js';
import { useMovieAwardCounts } from '../../components/MovieAwardsContext.jsx';
import { CATALOG_GENERATION_CHANGED_EVENT, fetchOwnershipChecks } from '../../api/library.js';
import { fetchCanonicalMovieDetails, markMovieDetailsCacheStale, movieDetailsCacheKey } from '../../api/movieDetails.js';
import { addMoviePayloadsToList, announceCurationChanged, CURATION_GENERATION_CHANGED_EVENT, fetchCurationJson, fetchUserListsCached } from '../../api/curation.js';
import { previewSourceReview } from '../../api/sourceReview.js';
import ListEditorModal from '../../components/ListEditorModal.jsx';
import DiscoverResultGrid from '../../components/DiscoverResultGrid.jsx';
import Pagination from '../../components/Pagination.jsx';
import Rating from '../../components/Rating.jsx';
import PosterEditorModal from '../../components/PosterEditorModal.jsx';
import PersonSearchCard from '../../components/PersonSearchCard.jsx';
import KeywordSearchCard from '../../components/KeywordSearchCard.jsx';
import WorkspacePathBar from '../../components/WorkspacePathBar.jsx';
import { MovieLanguageToggle, useTransientMovieLanguage } from '../../components/MovieLanguageToggle.jsx';
import SelectionCheckbox from '../../components/SelectionCheckbox.jsx';
import SourceReviewDialog from '../../components/SourceReviewDialog.jsx';
import AdvancedSearchBuilder from '../search/AdvancedSearchBuilder.jsx';
import {
  compileDiscoverSimpleQuery, createEmptyQuery, normalizeAdvancedQuery, querySignature, yearRangeDraft
} from '../search/advancedSearchModel.js';
import {
  DiscoverMovieCard, MovieExpandedCuration, MovieExpandedDetails, MovieExpandedFacts, MoviePlotDetailsButton, MovieReviewsButton, OwnedFileDetailsButton, PosterEditButton, PosterStateControls
} from '../../components/SharedMovieCards.jsx';
import TorrentActions from '../../components/TorrentActions.jsx';
import { UnifiedMovieCard } from '../../components/movie-card/MovieCard.jsx';
import { cx, formatCount, movieKey } from '../../utils/appUtils.js';
import useCardGridMetrics from '../../hooks/useCardGridMetrics.js';
import useMovieCollectionCache from '../../hooks/useMovieCollectionCache.js';
import {
  discoverMoviePayload, listsForDiscoverMovie,
  ownedMovieFor, removeOwnershipPaths, replaceOwnershipScope, sortTorrentVariants
} from '../../discoverUtils.js';
import { applySystemListState, getCompactQualityLabel, isLowQuality, movieIdentityKey, moviePayload } from '../../utils/libraryUtils.js';
import { formatVoteCount } from '../../utils/moviePresentation.js';

const discoverLists = [
  { value: 'trending_week', label: 'Trending Week' },
  { value: 'catalog', label: 'TMDB Catalog' },
  { value: 'trending_today', label: 'Trending Today' },
  { value: 'now_playing', label: 'Now Playing' },
  { value: 'upcoming', label: 'Upcoming' },
  { value: 'popular', label: 'Popular' },
  { value: 'top_rated', label: 'Top Rated' },
  { value: 'best_all_time', label: 'Best All Time' }
];

function boundedScanError(data) {
  if (!data?.budget_exhausted) return '';
  return 'TMDB reached the safe scan limit before filling this page. Retry to continue the bounded scan.';
}

function relationshipSummaryKey(context) {
  return context?.type === 'related' && context.movie?.tmdb_id
    ? `${context.movie.tmdb_id}:${context.relationshipSource || 'all'}`
    : '';
}

function PaginatedDiscoverResults({ children, pagination }) {
  if (!pagination) return children;
  const topAriaLabel = pagination.ariaLabel.replace(/ pagination$/i, ' page controls above results');
  const singlePageSummary = pagination.totalPages != null && pagination.totalPages <= 1 && pagination.total > 0 && pagination.summary;
  return (
    <>
      <Pagination {...pagination} ariaLabel={topAriaLabel} />
      {singlePageSummary && <p className="discover-result-scope" role="status">{pagination.summary}</p>}
      {children}
      <Pagination {...pagination} />
    </>
  );
}

const discoverLanguages = [
  { value: '', label: 'All languages' },
  { value: 'en', label: 'English' },
  { value: 'ar', label: 'Arabic' },
  { value: 'fr', label: 'French' },
  { value: 'es', label: 'Spanish' },
  { value: 'de', label: 'German' },
  { value: 'it', label: 'Italian' },
  { value: 'pt', label: 'Portuguese' },
  { value: 'ru', label: 'Russian' },
  { value: 'ja', label: 'Japanese' },
  { value: 'ko', label: 'Korean' },
  { value: 'zh', label: 'Chinese' },
  { value: 'hi', label: 'Hindi' },
  { value: 'tr', label: 'Turkish' },
  { value: 'nl', label: 'Dutch' },
  { value: 'sv', label: 'Swedish' },
  { value: 'pl', label: 'Polish' },
  { value: 'da', label: 'Danish' },
  { value: 'fi', label: 'Finnish' },
  { value: 'no', label: 'Norwegian' }
];

export default function DiscoverWorkspace({
  active = true,
  followed,
  notify,
  onPlay,
  onStream,
  streamingAvailable,
  streamingLabel,
  onFindTorrent,
  onOpenTrailer,
  onManualTorrentSearch,
  onFollow,
  tmdbQuery,
  setTmdbQuery,
  browseQuery,
  setBrowseQuery,
  searchRequest,
  relationshipRequest,
  onReturnToSection,
  listRequest,
  movieRequest,
  activeTab,
  setActiveTab,
  onOpenFileDetails,
  mediaNavigation
}) {
  const ai = useAIProvider();
  const gpt = useAIJob('F1');
  const [pickSource, setPickSource] = useState(null);
  const [pickCount, setPickCount] = useState('');
  const pickRequestedSourceRef = useRef(null);
  const [controlsExpandedByTab, setControlsExpandedByTab] = useState({});
  const [discoverList, setDiscoverList] = useState('trending_week');
  const [discoverGenre, setDiscoverGenre] = useState('');
  const [discoverCountry, setDiscoverCountry] = useState('');
  const [discoverLanguageOptions, setDiscoverLanguageOptions] = useState(discoverLanguages);
  const [discoverCountryOptions, setDiscoverCountryOptions] = useState(discoverCountries);
  const [discoverMinVotes, setDiscoverMinVotes] = useState('0');
  const [discoverYearFrom, setDiscoverYearFrom] = useState('');
  const [discoverYearTo, setDiscoverYearTo] = useState('');
  const [discoverMinRating, setDiscoverMinRating] = useState('0');
  const [discoverSort, setDiscoverSort] = useState('auto');
  const [discoverOwnershipFilter, setDiscoverOwnershipFilter] = useState('all');
  const filterNoticeId = useId();
  const [discoverSearchKind, setDiscoverSearchKind] = useState('movies');
  const [advancedQuery, setAdvancedQuery] = useState(() => createEmptyQuery('discover'));
  const [executedAdvancedQuery, setExecutedAdvancedQuery] = useState(() => createEmptyQuery('discover'));
  const [discoverPeopleResults, setDiscoverPeopleResults] = useState([]);
  const [discoverPeoplePage, setDiscoverPeoplePage] = useState(1);
  const [discoverPeopleTotalPages, setDiscoverPeopleTotalPages] = useState(1);
  const [discoverPeopleTotalResults, setDiscoverPeopleTotalResults] = useState(0);
  const [discoverPeopleLoading, setDiscoverPeopleLoading] = useState(false);
  const [discoverPeopleError, setDiscoverPeopleError] = useState('');
  const [discoverKeywordResults, setDiscoverKeywordResults] = useState([]);
  const [discoverKeywordPage, setDiscoverKeywordPage] = useState(1);
  const [discoverKeywordTotalPages, setDiscoverKeywordTotalPages] = useState(1);
  const [discoverKeywordTotalResults, setDiscoverKeywordTotalResults] = useState(0);
  const [discoverKeywordLoading, setDiscoverKeywordLoading] = useState(false);
  const [discoverKeywordError, setDiscoverKeywordError] = useState('');
  const [discoverResults, setDiscoverResults] = useState([]);
  const [discoverPage, setDiscoverPage] = useState(1);
  const [discoverLocalPage, setDiscoverLocalPage] = useState(1);
  const [discoverTotalPages, setDiscoverTotalPages] = useState(1);
  const [discoverTotalResults, setDiscoverTotalResults] = useState(0);
  const [discoverHasPrevious, setDiscoverHasPrevious] = useState(false);
  const [discoverHasNext, setDiscoverHasNext] = useState(false);
  const [discoverTotalLabel, setDiscoverTotalLabel] = useState('');
  const [discoverLocalCriteria, setDiscoverLocalCriteria] = useState([]);
  const [discoverMode, setDiscoverMode] = useState('discover');
  const [discoverLoading, setDiscoverLoading] = useState(false);
  const [discoverError, setDiscoverError] = useState('');
  const [browseResolution, setBrowseResolution] = useState('all');
  const [browseIndexerOptions, setBrowseIndexerOptions] = useState([]);
  const [browseIndexerLoading, setBrowseIndexerLoading] = useState(false);
  const [browseIndexerError, setBrowseIndexerError] = useState('');
  const [pickerExpanded, setPickerExpanded] = useState(true);
  const [indexerListAttempt, setIndexerListAttempt] = useState(0);
  const [browseSort, setBrowseSort] = useState('seeders-desc');
  const [selectedVariants, setSelectedVariants] = useState({});
  const [pickPrompt, setPickPrompt] = useState('');
  const [pickResults, setPickResults] = useState([]);
  const [pickLocalPage, setPickLocalPage] = useState(1);
  const [pickModel, setPickModel] = useState('');
  const [pickLoading, setPickLoading] = useState(false);
  const [pickDraftEdits, setPickDraftEdits] = useState({});
  const [pickError, setPickError] = useState('');
  const [ownership, setOwnership] = useState({});
  const [detailsCache, setDetailsCache] = useState({});
  const {
    clear: clearCollectionCache,
    getView: getCollectionView,
    load: loadMovieCollection,
    storeLoaded: storeLoadedCollection
  } = useMovieCollectionCache();
  const [userLists, setUserLists] = useState([]);
  const [expandedMovieKey, setExpandedMovieKey] = useState('');
  const [listEditorTarget, setListEditorTarget] = useState(null);
  const [discoverContext, setDiscoverContext] = useState(null);
  const [relatedSummary, setRelatedSummary] = useState({ key: '', total: null, loading: false, error: '' });
  const [discoverContextSourceResults, setDiscoverContextSourceResults] = useState([]);
  const [discoverHistory, setDiscoverHistory] = useState([]);
  const [pickContext, setPickContext] = useState(null);
  const [pickHistory, setPickHistory] = useState([]);
  const [posterEditor, setPosterEditor] = useState(null);
  const [selectedDiscoverByKey, setSelectedDiscoverByKey] = useState(() => new Map());
  const [sourceReview, setSourceReview] = useState(null);
  const [isNavigatingDiscoverContext, setIsNavigatingDiscoverContext] = useState(() => Boolean(
    relationshipRequest?.requestId || movieRequest?.requestId
  ));
  const discoverRequestSeq = useRef(0);
  const relatedSummaryRequestSeq = useRef(0);
  const restoringSnapshotRef = useRef(false);
  const browserSnapshotsRef = useRef(new Map());
  const browserSequenceRef = useRef(0);
  const pickRequestSeq = useRef(0);
  const discoverAbortRef = useRef(null);
  const pickAbortRef = useRef(null);
  const handledRelationshipRequestRef = useRef(0);
  const handledListRequestRef = useRef(0);
  const handledMovieRequestRef = useRef(0);
  const advancedImportedRef = useRef(false);
  const discoverResultIdentityRef = useRef('');
  const {
    gridRef: discoverMovieGridRef,
    pageSize: discoverMoviePageSize
  } = useCardGridMetrics({ target: 40, max: 100, bias: 'lower' });
  const {
    gridRef: discoverPeopleGridRef,
    pageSize: discoverPeoplePageSize
  } = useCardGridMetrics({ target: 20, max: 100, bias: 'lower' });

  const discoverYearDraft = useMemo(() => yearRangeDraft(discoverYearFrom, discoverYearTo), [discoverYearFrom, discoverYearTo]);
  const additionalFilterSummary = [
    discoverCountry && `Country: ${discoverCountryOptions.find((item) => item.value === discoverCountry)?.label || discoverCountry}`,
    discoverMinVotes !== '0' && `Votes: ${formatCount(discoverMinVotes)}+`,
    discoverYearFrom.trim() && `Year from: ${discoverYearFrom}${discoverYearDraft.ready ? '' : ' (draft)'}`,
    discoverYearTo.trim() && `Year to: ${discoverYearTo}${discoverYearDraft.ready ? '' : ' (draft)'}`,
    discoverMinRating !== '0' && `Rating: ${discoverMinRating}+`
  ].filter(Boolean);
  const simpleDiscoverQuery = useMemo(() => compileDiscoverSimpleQuery({
    query: tmdbQuery,
    genre: discoverGenre,
    genreLabel: discoverGenres.find((item) => item.value === discoverGenre)?.label,
    country: discoverCountry,
    countryLabel: discoverCountryOptions.find((item) => item.value === discoverCountry)?.label,
    minimumVotes: discoverMinVotes,
    yearFrom: discoverYearFrom,
    yearTo: discoverYearTo,
    minRating: discoverMinRating,
    availability: discoverOwnershipFilter,
    feed: discoverList,
    sort: discoverSort
  }), [tmdbQuery, discoverGenre, discoverCountry, discoverCountryOptions, discoverMinVotes, discoverYearFrom, discoverYearTo, discoverMinRating, discoverOwnershipFilter, discoverList, discoverSort]);
  const {
    gridRef: discoverKeywordGridRef,
    pageSize: discoverKeywordPageSize
  } = useCardGridMetrics({ target: 20, max: 100, bias: 'lower' });
  const {
    gridRef: pickMovieGridRef,
    pageSize: pickMoviePageSize
  } = useCardGridMetrics({ target: 20, max: 100, bias: 'lower' });

  useEffect(() => () => {
    discoverAbortRef.current?.abort();
    pickAbortRef.current?.abort();
  }, []);

  useEffect(() => {
    let cancelled = false;
    fetchJson('/api/tmdb/filter-options')
      .then((data) => {
        if (cancelled) return;
        const languages = Array.isArray(data.languages) ? data.languages.filter((item) => item?.value && item?.label) : [];
        const countries = Array.isArray(data.countries) ? data.countries.filter((item) => item?.value && item?.label) : [];
        if (languages.length) setDiscoverLanguageOptions([{ value: '', label: 'All languages' }, ...languages]);
        if (countries.length) setDiscoverCountryOptions([{ value: '', label: 'All countries' }, ...countries]);
      })
      .catch(() => {
        // The built-in common options remain available when TMDB configuration is unavailable.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  function beginDiscoverRequest() {
    discoverAbortRef.current?.abort();
    const controller = new AbortController();
    discoverAbortRef.current = controller;
    const requestSeq = discoverRequestSeq.current + 1;
    discoverRequestSeq.current = requestSeq;
    return { controller, requestSeq };
  }

  function beginPickRequest() {
    pickAbortRef.current?.abort();
    const controller = new AbortController();
    pickAbortRef.current = controller;
    const requestSeq = pickRequestSeq.current + 1;
    pickRequestSeq.current = requestSeq;
    return { controller, requestSeq };
  }

  function isAbortedRequest(error) {
    return error?.name === 'AbortError';
  }

  useEffect(() => {
    const clearDetailCaches = () => {
      setDetailsCache(markMovieDetailsCacheStale);
      clearCollectionCache();
    };
    window.addEventListener(CATALOG_GENERATION_CHANGED_EVENT, clearDetailCaches);
    return () => window.removeEventListener(CATALOG_GENERATION_CHANGED_EVENT, clearDetailCaches);
  }, [clearCollectionCache]);

  useEffect(() => {
    const clearCurationCaches = () => {
      clearCollectionCache();
    };
    window.addEventListener(CURATION_GENERATION_CHANGED_EVENT, clearCurationCaches);
    return () => window.removeEventListener(CURATION_GENERATION_CHANGED_EVENT, clearCurationCaches);
  }, [clearCollectionCache]);

  function updateOwnedPoster(path, posterUrl) {
    setOwnership((state) => Object.fromEntries(
      Object.entries(state).map(([key, value]) => [
        key,
        value?.path === path ? { ...value, poster_url: posterUrl } : value
      ])
    ));
  }

  async function checkOwnership(movies) {
    const payload = (movies || []).filter((movie) => movie?.title);
    if (!payload.length) return;
    try {
      const ownershipResults = await fetchOwnershipChecks(payload);
      setOwnership((state) => replaceOwnershipScope(state, payload, ownershipResults));
    } catch {
      // Ownership is best effort for online discovery.
    }
  }

  const browse = useIndexerBrowse({
    sort: browseSort, resolution: browseResolution, onOwnership: checkOwnership, indexers: browseIndexerLoading || browseIndexerError ? null : browseIndexerOptions,
    onIndexers: setBrowseIndexerOptions,
    onScopeChange: () => {
      setSelectedVariants({});
      setSelectedDiscoverByKey(new Map());
    }
  });
  const { rows: browseRows, filtered: filteredBrowseRows, loadBrowse } = browse;
  const { started: browseHasLoaded, source: browseIndexer, loading: browseLoading, error: browseError } = browse.view;
  const browseMode = !browseHasLoaded ? 'idle' : browse.view.query ? 'search' : 'latest';
  const browseHiddenCount = browseRows.filter(row => !row.metadata?.tmdb_id).length;
  const releaseCount = browseRows.reduce((total, row) => total + (row.release_count ?? row.variants.length), 0);
  const checkedAt = browse.view.pending?.checked_at || browse.view.shown?.checked_at;
  const feedSummary = browse.view.shown && [
    `${formatCount(browseRows.length)} movie${browseRows.length === 1 ? '' : 's'} from ${formatCount(releaseCount)} release${releaseCount === 1 ? '' : 's'}`,
    filteredBrowseRows.length !== browseRows.length && `${formatCount(filteredBrowseRows.length)} shown`,
    checkedAt && `Last checked ${new Date(checkedAt).toLocaleString()}`,
    browseLoading && 'Checking…'
  ].filter(Boolean).join(' · ');

  const ownershipScopeMovies = useMemo(() => (
    [...discoverResults, ...browseRows, ...pickResults].filter((movie) => movie?.title)
  ), [browseRows, discoverResults, pickResults]);

  useEffect(() => {
    const refreshOwnership = (event) => {
      setOwnership((state) => removeOwnershipPaths(state, event?.detail?.deleted_paths));
      checkOwnership(ownershipScopeMovies);
    };
    window.addEventListener('cp-library-changed', refreshOwnership);
    window.addEventListener(CATALOG_GENERATION_CHANGED_EVENT, refreshOwnership);
    return () => {
      window.removeEventListener('cp-library-changed', refreshOwnership);
      window.removeEventListener(CATALOG_GENERATION_CHANGED_EVENT, refreshOwnership);
    };
  }, [ownershipScopeMovies]);

  const loadUserLists = useCallback(async (options = {}) => {
    try {
      const data = await fetchUserListsCached({ force: Boolean(options?.force) });
      setUserLists(data.lists || []);
    } catch (error) {
      notify(`Lists unavailable: ${error.message}`, 'error');
    }
  }, [notify]);

  useEffect(() => {
    loadUserLists();
    window.addEventListener('cp-curation-changed', loadUserLists);
    return () => window.removeEventListener('cp-curation-changed', loadUserLists);
  }, [loadUserLists]);

  function discoverBaseLabel() {
    if (discoverMode === 'search' && tmdbQuery.trim()) return `Search: ${tmdbQuery.trim()}`;
    const listLabel = discoverLists.find((item) => item.value === discoverList)?.label || 'Discover Home';
    const genreLabel = discoverGenres.find((item) => item.value === discoverGenre)?.label || '';
    return genreLabel && discoverGenre ? `${listLabel} / ${genreLabel}` : listLabel;
  }

  function hasAdvancedDiscoverCriteria() {
    return Boolean(
      discoverGenre
      || discoverCountry
      || discoverMinVotes !== '0'
      || discoverYearFrom.trim()
      || discoverYearTo.trim()
      || discoverMinRating !== '0'
      || discoverSort !== 'auto'
    );
  }

  function isRefinedTitleSearch() {
    return discoverMode === 'search' && Boolean(tmdbQuery.trim()) && hasAdvancedDiscoverCriteria();
  }

  function discoverCriteriaKey() {
    return JSON.stringify(discoverSearchKind === 'advanced' ? executedAdvancedQuery : simpleDiscoverQuery);
  }

  function finiteDiscoverQuery(contextType) {
    const query = discoverSearchKind === 'advanced' ? executedAdvancedQuery : simpleDiscoverQuery;
    if (contextType !== 'collection' || discoverSearchKind === 'advanced') return query;
    return { ...query, groups: query.groups.filter((group) => group.type !== 'title') };
  }

  function compileCurrentDiscoverQuery(search) {
    return compileDiscoverSimpleQuery({
      query: search,
      genre: discoverGenre,
      genreLabel: discoverGenres.find((item) => item.value === discoverGenre)?.label,
      country: discoverCountry,
      countryLabel: discoverCountryOptions.find((item) => item.value === discoverCountry)?.label,
      minimumVotes: discoverMinVotes,
      yearFrom: discoverYearFrom,
      yearTo: discoverYearTo,
      minRating: discoverMinRating,
      availability: discoverOwnershipFilter,
      feed: discoverList,
      sort: discoverSort
    });
  }

  function setDiscoverCriterion(setter, value, defaultValue) {
    if (!discoverContext && (value !== defaultValue || hasAdvancedDiscoverCriteria())) {
      setDiscoverList('catalog');
    }
    setter(value);
  }

  function resetDiscoverCriteria() {
    setDiscoverGenre('');
    setDiscoverCountry('');
    setDiscoverMinVotes('0');
    setDiscoverYearFrom('');
    setDiscoverYearTo('');
    setDiscoverMinRating('0');
    setDiscoverSort('auto');
    if (!discoverContext) setDiscoverList('trending_week');
  }

  function clearDiscoverCriteriaForFilmography() {
    setDiscoverSearchKind('movies');
    setTmdbQuery('');
    resetDiscoverCriteria();
    setDiscoverList('catalog');
    setDiscoverOwnershipFilter('all');
  }

  function selectDiscoverList(value) {
    setTmdbQuery('');
    setDiscoverContext(null);
    setDiscoverContextSourceResults([]);
    setDiscoverList(value);
    if (value !== 'catalog') {
      setDiscoverGenre('');
      setDiscoverCountry('');
      setDiscoverMinVotes('0');
      setDiscoverYearFrom('');
      setDiscoverYearTo('');
      setDiscoverMinRating('0');
      setDiscoverSort('auto');
    }
  }

  function currentDiscoverSnapshot(snapshotTab = activeTab) {
    return {
      activeTab: snapshotTab,
      controlsExpanded: Boolean(controlsExpandedByTab[snapshotTab]),
      label: discoverContext?.label || discoverBaseLabel(),
      context: discoverContext,
      results: discoverResults,
      contextSourceResults: discoverContextSourceResults,
      page: discoverPage,
      localPage: discoverLocalPage,
      expandedMovieKey,
      scrollTop: document.querySelector('.workspace')?.scrollTop || 0,
      totalPages: discoverTotalPages,
      totalResults: discoverTotalResults,
      relatedSummary,
      hasPrevious: discoverHasPrevious,
      hasNext: discoverHasNext,
      mode: discoverMode,
      query: tmdbQuery,
      searchKind: discoverSearchKind,
      peopleResults: discoverPeopleResults,
      peoplePage: discoverPeoplePage,
      peopleTotalPages: discoverPeopleTotalPages,
      peopleTotalResults: discoverPeopleTotalResults,
      peopleError: discoverPeopleError,
      keywordResults: discoverKeywordResults,
      keywordPage: discoverKeywordPage,
      keywordTotalPages: discoverKeywordTotalPages,
      keywordTotalResults: discoverKeywordTotalResults,
      keywordError: discoverKeywordError,
      ownershipFilter: discoverOwnershipFilter,
      list: discoverList,
      genre: discoverGenre,
      country: discoverCountry,
      minVotes: discoverMinVotes,
      yearFrom: discoverYearFrom,
      yearTo: discoverYearTo,
      minRating: discoverMinRating,
      sort: discoverSort,
      advancedQuery,
      executedAdvancedQuery,
      totalLabel: discoverTotalLabel,
      localCriteria: discoverLocalCriteria
    };
  }

  function currentPickSnapshot() {
    return {
      label: pickContext?.label || (pickResults.length ? 'AI Picks' : 'Pick My Movie'),
      context: pickContext,
      results: pickResults,
      model: pickModel
    };
  }

  function restoreDiscoverSnapshot(snapshot, nextHistory) {
    relatedSummaryRequestSeq.current += 1;
    if (snapshot.externalSection) {
      setDiscoverHistory(nextHistory || []);
      onReturnToSection?.(snapshot.externalSection);
      return;
    }
    restoringSnapshotRef.current = true;
    setIsNavigatingDiscoverContext(false);
    setActiveTab(snapshot.activeTab || 'explore');
    setControlsExpandedByTab(current => ({ ...current, [snapshot.activeTab || 'explore']: Boolean(snapshot.controlsExpanded) }));
    restoreWorkspaceScroll(snapshot.scrollTop);
    discoverAbortRef.current?.abort();
    discoverRequestSeq.current += 1;
    setDiscoverLoading(false);
    setDiscoverPeopleLoading(false);
    setDiscoverKeywordLoading(false);
    setDiscoverResults(snapshot.results || []);
    setDiscoverPage(snapshot.page || 1);
    setDiscoverLocalPage(snapshot.localPage || 1);
    setDiscoverTotalPages(snapshot.totalPages ?? 1);
    setDiscoverTotalResults(snapshot.totalResults ?? 0);
    setDiscoverHasPrevious(Boolean(snapshot.hasPrevious));
    setDiscoverHasNext(Boolean(snapshot.hasNext));
    setDiscoverMode(snapshot.mode || 'discover');
    setDiscoverContext(snapshot.context || null);
    setRelatedSummary(snapshot.relatedSummary || { key: '', total: null, loading: false, error: '' });
    setDiscoverContextSourceResults(snapshot.contextSourceResults || []);
    setTmdbQuery(snapshot.query || '');
    setDiscoverSearchKind(snapshot.searchKind || 'movies');
    setDiscoverPeopleResults(snapshot.peopleResults || []);
    setDiscoverPeoplePage(snapshot.peoplePage || 1);
    setDiscoverPeopleTotalPages(snapshot.peopleTotalPages || 1);
    setDiscoverPeopleTotalResults(snapshot.peopleTotalResults || 0);
    setDiscoverPeopleError(snapshot.peopleError || '');
    setDiscoverKeywordResults(snapshot.keywordResults || []);
    setDiscoverKeywordPage(snapshot.keywordPage || 1);
    setDiscoverKeywordTotalPages(snapshot.keywordTotalPages || 1);
    setDiscoverKeywordTotalResults(snapshot.keywordTotalResults || 0);
    setDiscoverKeywordError(snapshot.keywordError || '');
    setDiscoverOwnershipFilter(snapshot.ownershipFilter || 'all');
    setDiscoverList(snapshot.list || 'trending_week');
    setDiscoverGenre(snapshot.genre || '');
    setDiscoverCountry(snapshot.country || '');
    setDiscoverMinVotes(snapshot.minVotes || '0');
    setDiscoverYearFrom(snapshot.yearFrom || '');
    setDiscoverYearTo(snapshot.yearTo || '');
    setDiscoverMinRating(snapshot.minRating || '0');
    setDiscoverSort(snapshot.sort || 'auto');
    setAdvancedQuery(snapshot.advancedQuery || createEmptyQuery('discover'));
    setExecutedAdvancedQuery(snapshot.executedAdvancedQuery || snapshot.advancedQuery || createEmptyQuery('discover'));
    setDiscoverTotalLabel(snapshot.totalLabel || '');
    setDiscoverLocalCriteria(snapshot.localCriteria || []);
    setDiscoverError('');
    setDiscoverHistory(nextHistory || []);
    setExpandedMovieKey(snapshot.expandedMovieKey || '');
    checkOwnership(snapshot.results || []);
    if (snapshot.context?.type === 'related' && !(snapshot.results || []).length) {
      loadContextPage('explore', snapshot.context, { page: snapshot.page || 1 });
    }
    if (snapshot.context?.type === 'related' && snapshot.relatedSummary?.total == null) {
      loadRelationshipSummary(snapshot.context);
    }
  }

  function pushDiscoverBrowserEntry(snapshot = currentDiscoverSnapshot()) {
    const key = window.history.state?.cpDiscover;
    if (key) browserSnapshotsRef.current.set(key, { snapshot, history: discoverHistory });
    window.history.pushState({ ...window.history.state, cpDiscover: `related-${Date.now()}-${++browserSequenceRef.current}` }, '', '/discover');
  }

  useLayoutEffect(() => {
    if (window.location.pathname !== '/discover') return;
    let key = window.history.state?.cpDiscover;
    if (!key) {
      key = `discover-${Date.now()}-${++browserSequenceRef.current}`;
      window.history.replaceState({ ...window.history.state, cpDiscover: key }, '', window.location.href);
    }
    browserSnapshotsRef.current.set(key, { snapshot: currentDiscoverSnapshot(), history: discoverHistory });
  });
  useEffect(() => {
    const onPop = (event) => {
      const saved = browserSnapshotsRef.current.get(event.state?.cpDiscover);
      if (saved) restoreDiscoverSnapshot(saved.snapshot, saved.history);
    };
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  });
  useEffect(() => {
    const workspace = document.querySelector('.workspace');
    const saveScroll = () => {
      if (window.location.pathname !== '/discover') return;
      const saved = browserSnapshotsRef.current.get(window.history.state?.cpDiscover);
      if (saved) saved.snapshot.scrollTop = workspace.scrollTop;
    };
    workspace?.addEventListener('scroll', saveScroll, { passive: true });
    return () => workspace?.removeEventListener('scroll', saveScroll);
  }, []);

  function loadRelationshipSummary(context) {
    const key = relationshipSummaryKey(context);
    if (!key) return;
    const requestSeq = ++relatedSummaryRequestSeq.current;
    setRelatedSummary({ key, total: null, loading: true, error: '' });
    const params = new URLSearchParams(context.baseUrl.split('?')[1] || '');
    params.set('summary', '1');
    params.set('page_size', String(discoverMoviePageSize));
    fetchJson(`/api/tmdb/related?${params.toString()}`).then((data) => {
      if (requestSeq !== relatedSummaryRequestSeq.current) return;
      const total = Number(data.total_results);
      if (!Number.isSafeInteger(total) || total < 0) throw new Error('Invalid related movie count');
      setRelatedSummary({ key, total, loading: false, error: '' });
    }).catch(() => {
      if (requestSeq !== relatedSummaryRequestSeq.current) return;
      setRelatedSummary({ key, total: null, loading: false, error: 'Exact count unavailable.' });
    });
  }

  async function loadRelatedContext(context, { expandedMovie = null } = {}) {
    const source = context.relationshipSource || 'all';
    const nextContext = {
      ...context,
      relationshipSource: source,
      baseUrl: `/api/tmdb/related?tmdb_id=${encodeURIComponent(context.movie.tmdb_id)}&source=${source}`
    };
    loadRelationshipSummary(nextContext);
    try {
      await loadContextPage('explore', nextContext, { page: 1, expandedMovie });
    } finally {
      setIsNavigatingDiscoverContext(false);
    }
  }

  function selectRelationshipSource(source) {
    setExpandedMovieKey('');
    loadRelatedContext({ ...discoverContext, relationshipSource: source });
  }

  function openRequestedMovie(movie, label) {
    setDiscoverLoading(false);
    setDiscoverError('');
    setDiscoverSearchKind('movies');
    setDiscoverResults([movie]);
    setDiscoverContextSourceResults([movie]);
    setDiscoverPage(1);
    setDiscoverLocalPage(1);
    setDiscoverTotalPages(1);
    setDiscoverTotalResults(1);
    setDiscoverMode('context');
    setDiscoverOwnershipFilter('all');
    setDiscoverContext({ type: 'movie', label: label || movie.title, criteriaKey: discoverCriteriaKey() });
    setExpandedMovieKey(movieKey(movie));
    checkOwnership([movie]);
    loadDiscoverDetails(movie).finally(() => setIsNavigatingDiscoverContext(false));
  }

  function restorePickSnapshot(snapshot, nextHistory) {
    pickAbortRef.current?.abort();
    pickRequestSeq.current += 1;
    setPickLoading(false);
    setPickResults(snapshot.results || []);
    setPickModel(snapshot.model || pickModel);
    setPickContext(snapshot.context || null);
    setPickError('');
    setPickHistory(nextHistory || []);
    setExpandedMovieKey('');
    checkOwnership(snapshot.results || []);
  }

  function resetDiscoverPath() {
    if (discoverHistory.length && !discoverHistory[0].externalSection) {
      restoreDiscoverSnapshot(discoverHistory[0], []);
      return;
    }
    setDiscoverHistory([]);
    setDiscoverContext(null);
    setExpandedMovieKey('');
    loadDiscover({ append: false, search: discoverMode === 'search' ? tmdbQuery : '' });
  }

  function resetPickPath() {
    if (pickHistory.length) {
      restorePickSnapshot(pickHistory[0], []);
    }
  }

  async function fetchListMovies(list, { signal } = {}) {
    const movies = list?.movies || [];
    const enriched = [];
    for (let index = 0; index < movies.length; index += 6) {
      const batch = await Promise.all(movies.slice(index, index + 6).map(async (movie) => {
        if (movie?.genres?.length || movie?.plot) return movie;
        try {
          const query = `${movie.title || ''} ${movie.year || ''}`.trim();
          if (!query) return movie;
          const data = await fetchJson(`/api/tmdb/search?q=${encodeURIComponent(query)}&page=1&include_adult=false`, { signal });
          const match = (data.results || []).find((candidate) => (
            movie.tmdb_id && String(candidate.tmdb_id) === String(movie.tmdb_id)
          )) || (data.results || []).find((candidate) => (
            movie.year && String(candidate.year || '') === String(movie.year)
          )) || (data.results || [])[0];
          return match ? { ...match, path: movie.path || match.path || '' } : movie;
        } catch (error) {
          if (isAbortedRequest(error)) throw error;
          return movie;
        }
      }));
      enriched.push(...batch);
    }
    return enriched;
  }

  async function loadDiscover({ append = false, search = '', page, force = false } = {}) {
    const query = String(search || '').trim();
    const nextPage = page || (append ? discoverPage + 1 : 1);
    const requestQuery = discoverSearchKind === 'advanced'
      ? executedAdvancedQuery
      : compileCurrentDiscoverQuery(query);
    const resultIdentity = `${querySignature(requestQuery)}|${nextPage}|${discoverMoviePageSize}`;
    if (!append && !force && !discoverContext && discoverResultIdentityRef.current === resultIdentity) {
      setDiscoverMode(query ? 'search' : 'discover');
      return;
    }
    const { controller, requestSeq } = beginDiscoverRequest();
    setDiscoverLoading(true);
    setDiscoverPeopleLoading(false);
    setDiscoverKeywordLoading(false);
    setDiscoverError('');
    if (!append) {
      setDiscoverContext(null);
      setDiscoverContextSourceResults([]);
      setDiscoverHistory([]);
      setExpandedMovieKey('');
    }
    try {
      const data = await fetchJson('/api/tmdb/discover/advanced', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: requestQuery, page: nextPage, page_size: discoverMoviePageSize }),
        signal: controller.signal
      });
      if (requestSeq !== discoverRequestSeq.current) return;
      const scanError = boundedScanError(data);
      if (scanError) {
        setDiscoverTotalLabel(data.total_label || 'Bounded TMDB results');
        setDiscoverError(scanError);
        return;
      }
      const nextResults = data.results || [];
      const nextTotalPages = data.total_pages == null ? null : Math.max(1, Number(data.total_pages || 1));
      const responsePage = Math.max(1, Number(data.page || nextPage));
      if (nextTotalPages != null && nextPage > nextTotalPages && responsePage !== nextTotalPages) {
        await loadDiscover({ append: false, search: query, page: nextTotalPages });
        return;
      }
      setDiscoverResults((state) => (append ? [...state, ...nextResults] : nextResults));
      setDiscoverPage(responsePage);
      setDiscoverTotalPages(nextTotalPages);
      setDiscoverTotalResults(data.total_results ?? null);
      setDiscoverHasPrevious(data.has_previous ?? responsePage > 1);
      setDiscoverHasNext(data.has_next ?? (nextTotalPages != null && responsePage < nextTotalPages));
      setDiscoverTotalLabel(data.total_label || '');
      setDiscoverLocalCriteria(data.local_criteria || []);
      setDiscoverMode(query ? 'search' : 'discover');
      discoverResultIdentityRef.current = resultIdentity;
      checkOwnership(nextResults);
    } catch (error) {
      if (requestSeq !== discoverRequestSeq.current) return;
      if (isAbortedRequest(error)) return;
      setDiscoverError(error.message);
    } finally {
      if (requestSeq === discoverRequestSeq.current) {
        setDiscoverLoading(false);
      }
    }
  }

  async function searchDiscoverPeople({ page = 1, reset = false } = {}) {
    const query = tmdbQuery.trim();
    if (!query) return;
    const requestedPage = Math.max(1, Number(page || 1));
    const { controller, requestSeq } = beginDiscoverRequest();
    setDiscoverLoading(false);
    setDiscoverPeopleLoading(true);
    setDiscoverKeywordLoading(false);
    setDiscoverPeopleError('');
    if (reset) {
      setDiscoverPeopleResults([]);
      setDiscoverPeoplePage(1);
      setDiscoverPeopleTotalPages(1);
      setDiscoverPeopleTotalResults(0);
      setDiscoverKeywordResults([]);
      setDiscoverKeywordPage(1);
      setDiscoverKeywordTotalPages(1);
      setDiscoverKeywordTotalResults(0);
      setDiscoverKeywordError('');
      setDiscoverContext(null);
      setDiscoverContextSourceResults([]);
      setDiscoverHistory([]);
      setExpandedMovieKey('');
    }
    setDiscoverMode('people');
    try {
      const data = await fetchJson(`/api/tmdb/people/search?q=${encodeURIComponent(query)}&page=${requestedPage}&page_size=${discoverPeoplePageSize}&include_adult=false`, {
        signal: controller.signal
      });
      if (requestSeq !== discoverRequestSeq.current) return;
      const totalPages = Math.max(1, Number(data.total_pages || 1));
      const responsePage = Math.max(1, Number(data.page || requestedPage));
      if (requestedPage > totalPages && responsePage !== totalPages) {
        await searchDiscoverPeople({ page: totalPages, reset: false });
        return;
      }
      setDiscoverPeopleResults(data.results || []);
      setDiscoverPeoplePage(responsePage);
      setDiscoverPeopleTotalPages(totalPages);
      setDiscoverPeopleTotalResults(Number(data.total_results || 0));
    } catch (error) {
      if (requestSeq !== discoverRequestSeq.current) return;
      if (isAbortedRequest(error)) return;
      setDiscoverPeopleError(error.message);
    } finally {
      if (requestSeq === discoverRequestSeq.current) setDiscoverPeopleLoading(false);
    }
  }

  async function searchDiscoverKeywords({ page = 1, reset = false } = {}) {
    const query = tmdbQuery.trim();
    if (!query) return;
    const requestedPage = Math.max(1, Number(page || 1));
    const { controller, requestSeq } = beginDiscoverRequest();
    setDiscoverLoading(false);
    setDiscoverPeopleLoading(false);
    setDiscoverKeywordLoading(true);
    setDiscoverKeywordError('');
    if (reset) {
      setDiscoverKeywordResults([]);
      setDiscoverKeywordPage(1);
      setDiscoverKeywordTotalPages(1);
      setDiscoverKeywordTotalResults(0);
      setDiscoverPeopleResults([]);
      setDiscoverPeoplePage(1);
      setDiscoverPeopleTotalPages(1);
      setDiscoverPeopleTotalResults(0);
      setDiscoverPeopleError('');
      setDiscoverContext(null);
      setDiscoverContextSourceResults([]);
      setDiscoverHistory([]);
      setExpandedMovieKey('');
    }
    setDiscoverMode('keywords');
    try {
      const data = await fetchJson(`/api/tmdb/keywords/search?q=${encodeURIComponent(query)}&page=${requestedPage}&page_size=${discoverKeywordPageSize}`, {
        signal: controller.signal
      });
      if (requestSeq !== discoverRequestSeq.current) return;
      const totalPages = Math.max(1, Number(data.total_pages || 1));
      const responsePage = Math.max(1, Number(data.page || requestedPage));
      if (requestedPage > totalPages && responsePage !== totalPages) {
        await searchDiscoverKeywords({ page: totalPages, reset: false });
        return;
      }
      setDiscoverKeywordResults(data.results || []);
      setDiscoverKeywordPage(responsePage);
      setDiscoverKeywordTotalPages(totalPages);
      setDiscoverKeywordTotalResults(Number(data.total_results || 0));
    } catch (error) {
      if (requestSeq !== discoverRequestSeq.current) return;
      if (isAbortedRequest(error)) return;
      setDiscoverKeywordError(error.message);
    } finally {
      if (requestSeq === discoverRequestSeq.current) setDiscoverKeywordLoading(false);
    }
  }

  async function loadContextPage(target, context, { page = 1, expandedMovie = null, generationRetry = false } = {}) {
    if (!context?.baseUrl && !context?.query) return;
    const isPick = target === 'pick';
    const { controller, requestSeq } = isPick ? beginPickRequest() : beginDiscoverRequest();
    const requestedPage = Math.max(1, Number(page || 1));
    const [baseUrl, existingQuery = ''] = context.baseUrl.split('?');
    const params = new URLSearchParams(existingQuery);
    params.set('page', String(requestedPage));
    params.set('page_size', String(isPick ? pickMoviePageSize : discoverMoviePageSize));
    if (context.type === 'person-awards' && context.awardsGeneration != null) params.set('generation',String(context.awardsGeneration));
    const url = `${baseUrl}?${params.toString()}`;
    if (isPick) {
      setPickLoading(true);
      setPickError('');
      if (pickContext?.baseUrl !== context.baseUrl) setPickResults([]);
    } else {
      setDiscoverLoading(true);
      setDiscoverPeopleLoading(false);
      setDiscoverKeywordLoading(false);
      setDiscoverError('');
      if (discoverContext?.baseUrl !== context.baseUrl) setDiscoverResults([]);
    }
    setExpandedMovieKey('');
    try {
      const data = context.owner === 'advanced' && !isPick
        ? await fetchJson('/api/tmdb/discover/advanced', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ query: context.query, page: requestedPage, page_size: discoverMoviePageSize }),
            signal: controller.signal
          })
        : await fetchJson(url, { signal: controller.signal });
      if (isPick ? requestSeq !== pickRequestSeq.current : requestSeq !== discoverRequestSeq.current) return;
      const scanError = boundedScanError(data);
      if (!isPick && scanError) {
        setDiscoverTotalLabel(data.total_label || 'Bounded TMDB results');
        setDiscoverError(scanError);
        return;
      }
      const nextResults = data.results || [];
      const totalPages = data.total_pages == null ? null : Math.max(1, Number(data.total_pages || 1));
      const responsePage = Math.max(1, Number(data.page || requestedPage));
      if (totalPages != null && requestedPage > totalPages && responsePage !== totalPages) {
        await loadContextPage(target, context, { page: totalPages, expandedMovie });
        return;
      }
      const nextContext = {
        ...context,
        ...(context.type === 'person-awards' ? {awardsGeneration:data.awards_generation,awardWins:data.award_wins} : {}),
        page: responsePage,
        pageSize: Number(data.page_size || 20),
        totalPages,
        totalResults: data.total_results ?? null,
        sourceLimit: data.source_limit ?? context.sourceLimit ?? null,
        hasPrevious: data.has_previous ?? responsePage > 1,
        hasNext: data.has_next ?? (totalPages != null && responsePage < totalPages),
        criteriaKey: isPick ? context.criteriaKey || '' : context.criteriaKey || discoverCriteriaKey()
      };
      if (isPick) {
        setPickResults(nextResults);
        setPickContext(nextContext);
      } else {
        setDiscoverResults(nextResults);
        setDiscoverPage(responsePage);
        setDiscoverTotalPages(totalPages);
        setDiscoverTotalResults(data.total_results ?? null);
        setDiscoverHasPrevious(data.has_previous ?? responsePage > 1);
        setDiscoverHasNext(data.has_next ?? (totalPages != null && responsePage < totalPages));
        setDiscoverTotalLabel(data.total_label || '');
        setDiscoverLocalCriteria(data.local_criteria || []);
        setDiscoverContext(nextContext);
        setDiscoverContextSourceResults([]);
        setDiscoverMode(context.type || 'related');
        discoverResultIdentityRef.current = `context|${context.owner || 'provider'}|${context.baseUrl || ''}|${responsePage}|${discoverMoviePageSize}|${context.query ? querySignature(context.query) : ''}`;
      }
      checkOwnership(nextResults);
      if (!isPick && expandedMovie && nextResults.some((movie) => movieKey(movie) === movieKey(expandedMovie))) {
        setExpandedMovieKey(movieKey(expandedMovie));
        loadDiscoverDetails(expandedMovie);
      }
    } catch (error) {
      if (isPick ? requestSeq !== pickRequestSeq.current : requestSeq !== discoverRequestSeq.current) return;
      if (isAbortedRequest(error)) return;
      if (context.type === 'person-awards' && error.status === 409 && !generationRetry) {
        await loadContextPage(target,{...context,awardsGeneration:error.data?.awards_generation},{page:1,generationRetry:true});
        return;
      }
      if (isPick) setPickError(error.message);
      else setDiscoverError(error.message);
    } finally {
      if (isPick) {
        if (requestSeq === pickRequestSeq.current) setPickLoading(false);
      } else if (requestSeq === discoverRequestSeq.current) {
        setDiscoverLoading(false);
      }
    }
  }

  function relationshipQuery(type, value) {
    const active = discoverSearchKind === 'advanced' ? executedAdvancedQuery : simpleDiscoverQuery;
    return normalizeAdvancedQuery({
      ...active,
      mode: 'advanced',
      feed: 'catalog',
      groups: [
        ...active.groups.filter((group) => !['title', 'person', 'keyword'].includes(group.type)),
        { type, join: 'or', values: [value] }
      ]
    }, 'discover');
  }

  function personFilmographyEmptyText(name, refined) {
    return refined
      ? `No movies match the active Discover filters for ${name}.`
      : `No TMDB movies found for ${name}.`;
  }

  function filterFiniteDiscoverResults(results, contextType = '') {
    const activeQuery = finiteDiscoverQuery(contextType);
    const matchesNumber = (actual, value) => {
      const number = Number(actual || 0);
      if (value.operator === 'between') return number >= value.from && number <= value.to;
      if (value.operator === 'at_most') return number <= value.value;
      if (value.operator === 'exactly') return number === value.value;
      return number >= value.value;
    };
    const normalizedList = (items) => (items || []).map((item) => String(item?.id || item?.tmdb_id || item?.name || item).trim().toLowerCase());
    const valueMatches = (movie, type, value) => {
      const year = Number(String(movie.release_date || movie.year || '').slice(0, 4) || 0);
      const owned = ownedMovieFor(movie, ownership);
      const memberships = listsForDiscoverMovie(movie, userLists, owned);
      if (type === 'title') return String(movie.title || '').toLowerCase().includes(String(value.text || '').toLowerCase());
      if (type === 'genre') {
        const genres = normalizedList([...(movie.genres || []), ...(movie.genre_ids || [])]);
        return genres.includes(String(value.id || '').toLowerCase()) || genres.includes(String(value.label || '').toLowerCase());
      }
      if (type === 'year') return matchesNumber(year, value);
      if (type === 'rating') return matchesNumber(movie.tmdb_rating || movie.vote_average, value);
      if (type === 'minimum_votes') return Number(movie.tmdb_vote_count || movie.vote_count || 0) >= Number(value.value || 0);
      if (type === 'language') {
        const language = String(movie.original_language || movie.language || '').toLowerCase();
        return [value.id, value.label].some((candidate) => language === String(candidate || '').toLowerCase());
      }
      if (type === 'country') return normalizedList(movie.origin_country || movie.countries).some((country) => [value.id, value.label].map((item) => String(item || '').toLowerCase()).includes(country));
      if (type === 'runtime') {
        const runtime = Number(movie.runtime || movie.runtime_minutes || 0);
        if (!runtime) return false;
        if (value.preset === 'short') return runtime < 60;
        if (value.preset === 'feature') return runtime >= 60 && runtime < 150;
        if (value.preset === 'long') return runtime >= 150;
        return runtime >= value.from && runtime <= value.to;
      }
      if (type === 'availability') return value.id === 'owned' ? Boolean(owned) : !owned;
      if (type === 'viewing_status') {
        const active = memberships.some((list) => list.system_type === value.id || list.id === value.id);
        return value.id === 'unwatched' ? !memberships.some((list) => list.system_type === 'watched' || list.id === 'watched') : active;
      }
      if (type === 'movie_list') return memberships.some((list) => String(list.id) === String(value.id));
      if (type === 'keyword') return normalizedList(movie.keywords).some((keyword) => [value.id, value.label].map((item) => String(item || '').toLowerCase()).includes(keyword));
      if (type === 'person') {
        const credits = value.role === 'director' ? movie.directors : value.role === 'writer' ? movie.writers : movie.cast;
        return normalizedList(credits).some((person) => [value.id, value.label].map((item) => String(item || '').toLowerCase()).includes(person));
      }
      return true;
    };
    const filtered = (results || []).filter((movie) => activeQuery.groups.every((group) => {
      const matches = group.values.map((value) => valueMatches(movie, group.type, value));
      return group.join === 'and' ? matches.every(Boolean) : matches.some(Boolean);
    }));
    const sort = activeQuery.sort.key;
    if (sort === 'popularity.desc') return [...filtered].sort((a, b) => Number(b.popularity || 0) - Number(a.popularity || 0));
    if (sort === 'vote_average.desc') return [...filtered].sort((a, b) => Number(b.tmdb_rating || 0) - Number(a.tmdb_rating || 0));
    if (sort === 'vote_count.desc') return [...filtered].sort((a, b) => Number(b.tmdb_vote_count || 0) - Number(a.tmdb_vote_count || 0));
    if (sort === 'primary_release_date.desc') return [...filtered].sort((a, b) => String(b.release_date || '').localeCompare(String(a.release_date || '')));
    if (sort === 'title.asc') return [...filtered].sort((a, b) => String(a.title || '').localeCompare(String(b.title || '')));
    return filtered;
  }

  function buildPersonMoviesContext(movie, role, person, labelPrefix = '', { fullFilmography = false } = {}) {
    const personId = person?.id || person?.tmdb_id;
    if (!personId) return;
    const labelRole = role === 'writer' ? 'Writer' : role === 'director' ? 'Director' : 'Actor';
    const prefix = labelPrefix || movie?.title || 'Movie';
    const relationshipValue = { id: String(personId), label: person.name, role };
    const clearQuery = fullFilmography ? compileDiscoverSimpleQuery({ feed: 'catalog', availability: 'all' }) : null;
    const query = fullFilmography
      ? normalizeAdvancedQuery({ ...clearQuery, mode: 'advanced', groups: [{ type: 'person', join: 'or', values: [relationshipValue] }] }, 'discover')
      : relationshipQuery('person', relationshipValue);
    const hasRefinements = !fullFilmography && (query.groups.some((group) => group.type !== 'person')
      || discoverSort !== 'auto'
      || (discoverSearchKind === 'advanced' && query.sort.key !== 'auto'));
    return {
      type: 'person',
      owner: hasRefinements ? 'advanced' : 'person-credits',
      label: `${prefix} > ${labelRole}: ${person.name}`,
      baseUrl: `/api/tmdb/person_movies?person_id=${encodeURIComponent(personId)}&role=${encodeURIComponent(role)}`,
      query,
      relationshipValue,
      ...(clearQuery ? { criteriaKey: JSON.stringify(clearQuery) } : {}),
      emptyText: personFilmographyEmptyText(person.name, hasRefinements)
    };
  }

  async function openSearchedPersonFilmography(person, role) {
    const context = buildPersonMoviesContext({}, role, person);
    if (!context) return;
    context.label = role === 'writer' ? 'Written films' : role === 'director' ? 'Directed films' : 'Acting credits';
    const selectionSnapshot = {
      ...currentDiscoverSnapshot(),
      label: person.name || 'TMDB person',
      mode: 'people',
      searchKind: 'people',
      peopleResults: discoverPeopleResults,
      peopleError: discoverPeopleError
    };
    setDiscoverSearchKind('movies');
    setTmdbQuery('');
    setDiscoverPeopleResults([]);
    setDiscoverPeopleError('');
    setDiscoverHistory((history) => [...history, selectionSnapshot]);
    setExpandedMovieKey('');
    setIsNavigatingDiscoverContext(true);
    try {
      await loadContextPage('explore', context, { page: 1 });
    } finally {
      setIsNavigatingDiscoverContext(false);
    }
  }

  function buildKeywordMoviesContext(keyword) {
    const keywordId = keyword?.tmdb_id || keyword?.id;
    const keywordName = String(keyword?.name || '').trim();
    if (!keywordId) return;
    const query = relationshipQuery('keyword', { id: String(keywordId), label: keywordName || String(keywordId) });
    const hasRefinements = query.groups.some((group) => group.type !== 'keyword')
      || discoverSort !== 'auto'
      || (discoverSearchKind === 'advanced' && query.sort.key !== 'auto');
    return {
      type: 'keyword',
      owner: hasRefinements ? 'advanced' : 'keyword-provider',
      label: `Keyword: ${keywordName || keywordId}`,
      baseUrl: `/api/tmdb/discover?list=catalog&keyword_id=${encodeURIComponent(keywordId)}&keyword_name=${encodeURIComponent(keywordName)}`,
      query,
      relationshipValue: { id: String(keywordId), label: keywordName || String(keywordId) },
      emptyText: `No TMDB movies found for ${keywordName || 'that keyword'}.`
    };
  }

  async function openSearchedKeywordMovies(keyword) {
    const context = buildKeywordMoviesContext(keyword);
    if (!context) return;
    const selectionSnapshot = {
      ...currentDiscoverSnapshot(),
      label: keyword.name || 'TMDB keyword',
      mode: 'keywords',
      searchKind: 'keywords',
      keywordResults: discoverKeywordResults,
      keywordError: discoverKeywordError
    };
    setDiscoverSearchKind('movies');
    setTmdbQuery('');
    setDiscoverKeywordResults([]);
    setDiscoverKeywordError('');
    setDiscoverHistory((history) => [...history, selectionSnapshot]);
    setExpandedMovieKey('');
    setIsNavigatingDiscoverContext(true);
    try {
      await loadContextPage('explore', context, { page: 1 });
    } finally {
      setIsNavigatingDiscoverContext(false);
    }
  }

  useEffect(() => {
    if (!relationshipRequest?.requestId || handledRelationshipRequestRef.current === relationshipRequest.requestId) return;
    handledRelationshipRequestRef.current = relationshipRequest.requestId;
    setIsNavigatingDiscoverContext(true);
    setActiveTab('explore');

    if (relationshipRequest.type === 'related') {
      discoverAbortRef.current?.abort();
      discoverRequestSeq.current += 1;
      const context = {
        type: 'related', label: `Related to ${relationshipRequest.movie.title}`,
        movie: relationshipRequest.movie,
        relationshipSource: relationshipRequest.relationshipSource || 'all',
        emptyText: 'No related movies found from TMDB.'
      };
      context.baseUrl = `/api/tmdb/related?tmdb_id=${encodeURIComponent(context.movie.tmdb_id)}&source=${context.relationshipSource}`;
      const previous = relationshipRequest.origin
        ? { label: relationshipRequest.origin.label, externalSection: relationshipRequest.origin.section }
        : { ...currentDiscoverSnapshot(relationshipRequest.originTab || 'explore'),
          label: relationshipRequest.originTab === 'pick' ? 'Pick My Movie' : relationshipRequest.originTab === 'browse' ? 'Browse Providers' : (discoverContext?.label || 'Discover') };
      if (!relationshipRequest.origin) pushDiscoverBrowserEntry(previous);
      const history = relationshipRequest.origin ? [previous] : [...discoverHistory, previous];
      setDiscoverSearchKind('movies');
      setDiscoverOwnershipFilter('all');
      setDiscoverHistory(history);
      loadRelatedContext(context, { expandedMovie: relationshipRequest.selectedMovie || null });
      return;
    }
    if (relationshipRequest.type === 'list') {
      browseList('explore', relationshipRequest.movie, relationshipRequest.list)
        .finally(() => setIsNavigatingDiscoverContext(false));
      return;
    }
    if (relationshipRequest.type === 'collection') {
      browseCollection('explore', relationshipRequest.movie, relationshipRequest.collection, { origin: relationshipRequest.origin })
        .finally(() => setIsNavigatingDiscoverContext(false));
      return;
    }

    if (relationshipRequest.type === 'person-awards') {
      const context=buildPersonAwardsContext(relationshipRequest.person,relationshipRequest.role,relationshipRequest.award);
      if (!context) {setIsNavigatingDiscoverContext(false);return;}
      const previous=relationshipRequest.origin ? {label:relationshipRequest.origin.label,externalSection:relationshipRequest.origin.section} : currentDiscoverSnapshot();
      if (!relationshipRequest.origin) pushDiscoverBrowserEntry(previous);
      setDiscoverHistory(history=>relationshipRequest.origin ? [previous] : [...history,previous]);
      clearDiscoverCriteriaForFilmography();
      loadContextPage('explore',context,{page:1}).finally(()=>setIsNavigatingDiscoverContext(false));
      return;
    }

    const context = buildPersonMoviesContext(
      relationshipRequest.movie,
      relationshipRequest.role,
      relationshipRequest.person,
      relationshipRequest.source || 'Library',
      { fullFilmography: Boolean(relationshipRequest.fullFilmography) }
    );
    if (!context) {
      setIsNavigatingDiscoverContext(false);
      return;
    }
    setDiscoverHistory((history) => relationshipRequest.origin
      ? [{ label: relationshipRequest.origin.label, externalSection: relationshipRequest.origin.section }]
      : [...history, currentDiscoverSnapshot()]);
    setExpandedMovieKey('');
    if (relationshipRequest.fullFilmography) {
      clearDiscoverCriteriaForFilmography();
    }
    loadContextPage('explore', context, { page: 1 }).finally(() => setIsNavigatingDiscoverContext(false));
  }, [relationshipRequest]);

  useEffect(() => {
    if (!listRequest?.requestId || handledListRequestRef.current === listRequest.requestId) return;
    handledListRequestRef.current = listRequest.requestId;
    setActiveTab('explore');
    selectDiscoverList(listRequest.list || 'trending_week');
  }, [listRequest]);

  useEffect(() => {
    if (!movieRequest?.requestId || handledMovieRequestRef.current === movieRequest.requestId) return;
    handledMovieRequestRef.current = movieRequest.requestId;
    const movie = movieRequest.movie;
    if (!movie?.tmdb_id) {
      setIsNavigatingDiscoverContext(false);
      return;
    }

    discoverAbortRef.current?.abort();
    discoverRequestSeq.current += 1;
    setDiscoverLoading(false);
    setDiscoverError('');
    setIsNavigatingDiscoverContext(true);
    setActiveTab('explore');
    const snapshot = currentDiscoverSnapshot();
    if (snapshot.context || snapshot.results?.length) {
      setDiscoverHistory((history) => [...history, snapshot]);
    } else {
      setDiscoverHistory([]);
    }
    openRequestedMovie(movie, `${movieRequest.source || 'Movie'}: ${movie.title || 'TMDB movie'}`);
  }, [movieRequest]);

  async function browsePerson(target, movie, role, person, { fullFilmography = false } = {}) {
    const showAll = fullFilmography && target === 'explore';
    const context = buildPersonMoviesContext(movie, role, person, '', { fullFilmography: showAll });
    if (!context) return;
    const isPick = target === 'pick';
    const snapshot = isPick ? currentPickSnapshot() : currentDiscoverSnapshot();
    if (isPick) setPickHistory((history) => [...history, snapshot]);
    else setDiscoverHistory((history) => [...history, snapshot]);
    setExpandedMovieKey('');
    if (showAll) {
      setIsNavigatingDiscoverContext(true);
      clearDiscoverCriteriaForFilmography();
    }
    try {
      await loadContextPage(target, context, { page: 1 });
    } finally {
      if (showAll) setIsNavigatingDiscoverContext(false);
    }
  }

  async function browsePersonAwards(target,movie,role,person,award) {
    const context=buildPersonAwardsContext(person,role,award);
    if (!context) return;
    const previous={...currentDiscoverSnapshot(target),label:target==='pick' ? 'Pick My Movie' : target==='browse' ? 'Browse Providers' : (discoverContext?.label || 'Discover')};
    pushDiscoverBrowserEntry(previous);
    setDiscoverHistory(history=>[...history,previous]);
    setIsNavigatingDiscoverContext(true);setActiveTab('explore');clearDiscoverCriteriaForFilmography();
    try {await loadContextPage('explore',context,{page:1});}
    finally {setIsNavigatingDiscoverContext(false);}
  }

  async function browseCollection(target, movie, collection, { origin } = {}) {
    if (!collection?.id) return;
    const isPick = target === 'pick';
    const snapshot = origin ? { label: origin.label, externalSection: origin.section } : isPick ? currentPickSnapshot() : currentDiscoverSnapshot();
    const { controller, requestSeq } = isPick ? beginPickRequest() : beginDiscoverRequest();
    if (isPick) {
      setPickLoading(true);
      setPickError('');
    } else {
      setDiscoverLoading(true);
      setDiscoverError('');
    }
    try {
      const collectionData = await fetchCurationJson(
        `/api/tmdb/collection?collection_id=${encodeURIComponent(collection.id)}`,
        { signal: controller.signal }
      );
      if (isPick ? requestSeq !== pickRequestSeq.current : requestSeq !== discoverRequestSeq.current) return;
      storeLoadedCollection({
        detail_source: 'tmdb_live',
        collection: { id: collection.id }
      }, collectionData);
      const results = collectionData.parts || [];
      const collectionName = collectionData.name || collection.name;
      const context = {
        type: 'collection',
        label: `${movie.title || 'Movie'} > ${collectionName}`,
        emptyText: results.length
          ? `No collection movies match the active Discover filters for ${collectionName}.`
          : `No TMDB collection movies found for ${collectionName}.`,
        sourceCount: results.length,
        criteriaKey: JSON.stringify(finiteDiscoverQuery('collection'))
      };
      if (isPick) {
        setPickHistory((history) => [...history, snapshot]);
        setPickResults(results);
        setPickContext(context);
      } else {
        const filteredResults = filterFiniteDiscoverResults(results, 'collection');
        setDiscoverHistory((history) => [...history, snapshot]);
        setTmdbQuery('');
        setDiscoverResults(filteredResults);
        setDiscoverContextSourceResults(results);
        setDiscoverPage(1);
        setDiscoverTotalPages(1);
        setDiscoverTotalResults(filteredResults.length);
        setDiscoverMode('collection');
        setDiscoverContext(context);
      }
      setExpandedMovieKey('');
      checkOwnership(results);
    } catch (error) {
      if (isPick ? requestSeq !== pickRequestSeq.current : requestSeq !== discoverRequestSeq.current) return;
      if (isAbortedRequest(error)) return;
      if (isPick) setPickError(error.message);
      else setDiscoverError(error.message);
    } finally {
      if (isPick ? requestSeq === pickRequestSeq.current : requestSeq === discoverRequestSeq.current) {
        if (isPick) setPickLoading(false);
        else setDiscoverLoading(false);
      }
    }
  }

  async function browseList(target, movie, list) {
    const fullList = userLists.find((item) => item.id === list?.id) || list;
    if (!fullList?.id) return;
    const isPick = target === 'pick';
    const snapshot = isPick ? currentPickSnapshot() : currentDiscoverSnapshot();
    const { controller, requestSeq } = isPick ? beginPickRequest() : beginDiscoverRequest();
    if (isPick) {
      setPickLoading(true);
      setPickError('');
    } else {
      setDiscoverLoading(true);
      setDiscoverError('');
    }
    try {
      const results = await fetchListMovies(fullList, { signal: controller.signal });
      if (isPick ? requestSeq !== pickRequestSeq.current : requestSeq !== discoverRequestSeq.current) return;
      const context = {
        type: 'list',
        label: `${movie.title || 'Movie'} > List: ${fullList.name}`,
        emptyText: `No movies found in ${fullList.name}.`,
        criteriaKey: discoverCriteriaKey()
      };
      if (isPick) {
        setPickHistory((history) => [...history, snapshot]);
        setPickResults(results);
        setPickContext(context);
      } else {
        const filteredResults = filterFiniteDiscoverResults(results);
        setDiscoverHistory((history) => [...history, snapshot]);
        setDiscoverResults(filteredResults);
        setDiscoverContextSourceResults(results);
        setDiscoverPage(1);
        setDiscoverTotalPages(1);
        setDiscoverTotalResults(filteredResults.length);
        setDiscoverMode('list');
        setDiscoverContext(context);
      }
      setExpandedMovieKey('');
      checkOwnership(results);
    } catch (error) {
      if (isPick ? requestSeq !== pickRequestSeq.current : requestSeq !== discoverRequestSeq.current) return;
      if (isAbortedRequest(error)) return;
      if (isPick) setPickError(error.message);
      else setDiscoverError(error.message);
    } finally {
      if (isPick ? requestSeq === pickRequestSeq.current : requestSeq === discoverRequestSeq.current) {
        if (isPick) setPickLoading(false);
        else setDiscoverLoading(false);
      }
    }
  }

  async function openTrailer(movie) {
    const owned = ownedMovieFor(movie, ownership);
    if (!movieDetailsCacheKey(movie, owned)) {
      onOpenTrailer(movie, '');
      return;
    }
    try {
      const details = await loadDiscoverDetails(movie, owned);
      onOpenTrailer(movie, details.trailer_url || '');
    } catch {
      onOpenTrailer(movie, '');
    }
  }

  async function loadDiscoverDetails(movie, owned = null) {
    const cacheKey = movieDetailsCacheKey(movie, owned);
    if (!cacheKey) return null;
    let details = detailsCache[cacheKey];
    if (!details || details.stale) {
      setDetailsCache((state) => ({ ...state, [cacheKey]: { loading: true, cast: [], directors: [], collection: {}, trailer_url: '' } }));
      try {
        details = await fetchCanonicalMovieDetails(movie, owned);
        setDetailsCache((state) => ({ ...state, [cacheKey]: details }));
      } catch (error) {
        details = { error: error.message, cast: [], directors: [], collection: {}, trailer_url: '' };
        setDetailsCache((state) => ({ ...state, [cacheKey]: details }));
      }
    }
    loadMovieCollection(details);
    return details;
  }

  function toggleMovieDetails(movie, owned = null) {
    const key = movieKey(movie);
    const nextKey = expandedMovieKey === key ? '' : key;
    setExpandedMovieKey(nextKey);
    if (nextKey) loadDiscoverDetails(movie, owned);
  }

  const expandedOwnershipMovie = ownershipScopeMovies.find((movie) => movieKey(movie) === expandedMovieKey) || null;
  const expandedOwnership = expandedOwnershipMovie ? ownedMovieFor(expandedOwnershipMovie, ownership) : null;
  const expandedDetailsKey = movieDetailsCacheKey(expandedOwnershipMovie, expandedOwnership);

  useEffect(() => {
    if (!expandedMovieKey || !expandedOwnershipMovie || !expandedDetailsKey) return;
    const cached = detailsCache[expandedDetailsKey];
    if (!cached || cached.stale) loadDiscoverDetails(expandedOwnershipMovie, expandedOwnership);
  }, [expandedDetailsKey]);

  async function createDiscoverList(name) {
    const created = await fetchCurationJson('/api/user/lists', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name })
    });
    await loadUserLists({ force: true });
    announceCurationChanged();
    notify(`List created: ${created.name}`);
    return created;
  }

  async function addDiscoverMovieToList(listId, movie) {
    await fetchCurationJson(`/api/user/lists/${encodeURIComponent(listId)}/movies`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ movie })
    });
    await loadUserLists({ force: true });
    announceCurationChanged();
    notify('Movie added to list');
  }

  async function addDiscoverMoviesToList(listId, movies) {
    const payloads = (movies || []).map((movie) => moviePayload(movie));
    await addMoviePayloadsToList(listId, payloads);
    await loadUserLists({ force: true });
    announceCurationChanged();
    notify(`${formatCount(payloads.length)} movie${payloads.length === 1 ? '' : 's'} added to list`);
    setSelectedDiscoverByKey(new Map());
  }

  async function removeDiscoverMovieFromList(listId, movie) {
    await fetchCurationJson(`/api/user/lists/${encodeURIComponent(listId)}/movies`, {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ movie })
    });
    await loadUserLists({ force: true });
    announceCurationChanged();
    notify('Movie removed from list');
  }

  async function toggleDiscoverSystemList(systemType, movie, owned) {
    const payload = discoverMoviePayload(movie, owned);
    const currentLists = listsForDiscoverMovie(movie, userLists, owned);
    const active = currentLists.some((list) => list.system_type === systemType || list.id === systemType);
    const nextActive = !active;
    setUserLists((current) => applySystemListState(current, systemType, payload, nextActive));
    try {
      await fetchCurationJson(`/api/user/system-lists/${encodeURIComponent(systemType)}/toggle`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ movie: payload, active: nextActive })
      });
    } catch (error) {
      setUserLists((current) => applySystemListState(current, systemType, payload, active));
      notify(error.message, 'error');
      return;
    }
    notify(`${movie.title} ${active ? 'removed from' : 'added to'} ${systemType === 'watched' ? 'Watched' : 'Watchlist'}`);
  }

  const gptPickAction = pickAction(gpt.job, pickPrompt, pickCount, pickDraftEdits);
  useEffect(() => { setPickDraftEdits({}); }, [gpt.job?.id]);

  async function askPickMyMovie(event) {
    event.preventDefault();
    if (ai.provider === 'chatgpt') {
      if (gpt.busy) return;
      if (gptPickAction.kind === 'stop') { await gpt.cancel(); return; }
      if (gptPickAction.kind === 'continue') { setPickError(''); await gpt.continueJob(); return; }
      if (gptPickAction.kind === 'review') { openAIReview('ai-control', null, gpt.job.output.prompt); return; }
    }
    const restart = ai.provider === 'chatgpt' && gptPickAction.kind === 'restart';
    const prompt = pickPrompt.trim() || (restart ? gpt.job.request.prompt : '');
    if (!prompt) {
      setPickError('Describe what you want to watch first.');
      return;
    }
    if (!ai.config) { setPickError('Wait for AI settings to load.'); return; }
    pickRequestedSourceRef.current = ai.provider;
    setPickSource(ai.provider);
    if (ai.provider === 'chatgpt') {
      if (pickCount.trim() && !exactCount(pickCount)) { setPickError('Enter a positive whole number.'); return; }
      pickAbortRef.current?.abort(); pickRequestSeq.current += 1;
      setPickError(''); setPickResults([]); setPickLoading(true); setPickContext(null); setPickHistory([]); setExpandedMovieKey('');
      try { await gpt.start('/api/ai/recommendations', { prompt,
        ...(pickCount.trim() ? { count: exactCount(pickCount) } : restart ? { count: gpt.job.requested_count } : {}) }, { followUp: !restart }); }
      catch { /* The job status keeps the failure visible. */ }
      return;
    }
    pickAbortRef.current?.abort();
    pickRequestSeq.current += 1;
    setPickLoading(true);
    setPickError('');
    setPickResults([]);
    setPickContext(null);
    setPickHistory([]);
    setExpandedMovieKey('');
    try {
      const data = await fetchJson('/api/ollama/recommend', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prompt })
      });
      const results = data.results || [];
      setPickResults(results);
      setPickModel(data.model || '');
      checkOwnership(results);
      notify(`${formatCount(results.length)} recommendations returned`, 'success');
    } catch (error) {
      setPickError(error.message);
    } finally {
      setPickLoading(false);
    }
  }

  useEffect(() => {
    if (gpt.job && !pickRequestedSourceRef.current) setPickSource('chatgpt');
    if (pickSource !== 'chatgpt' || pickContext) return;
    if (!gpt.job) {
      if (!gpt.busy) { setPickResults([]); setPickModel(''); setPickLoading(false); }
      return;
    }
    const rows = gpt.job.results || [];
    setPickResults(rows); setPickModel(gpt.job.selection.model);
    setPickLoading(gpt.busy || jobIsRunning(gpt.job));
    checkOwnership(rows);
  }, [gpt.job, gpt.error, gpt.busy, pickSource, pickContext]);

  useEffect(() => {
    if (restoringSnapshotRef.current) return;
    if (discoverSearchKind !== 'movies' || isNavigatingDiscoverContext || discoverContext || !discoverYearDraft.ready) return;
    loadDiscover({ append: false, search: tmdbQuery });
  }, [discoverList, discoverGenre, discoverCountry, discoverMinVotes, discoverYearFrom, discoverYearTo, discoverMinRating, discoverSort, discoverOwnershipFilter, discoverMoviePageSize, discoverSearchKind, isNavigatingDiscoverContext, discoverYearDraft.ready]);

  useEffect(() => {
    if (restoringSnapshotRef.current) return undefined;
    if (discoverSearchKind !== 'advanced' || isNavigatingDiscoverContext || discoverContext) return undefined;
    const timer = window.setTimeout(() => {
      setExecutedAdvancedQuery(advancedQuery);
      setDiscoverPage(1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [advancedQuery, discoverSearchKind, discoverContext, isNavigatingDiscoverContext]);

  useEffect(() => {
    if (restoringSnapshotRef.current) return;
    if (discoverSearchKind !== 'advanced' || isNavigatingDiscoverContext || discoverContext) return;
    loadDiscover({ append: false, search: '', page: 1 });
  }, [discoverSearchKind, executedAdvancedQuery, discoverMoviePageSize, isNavigatingDiscoverContext]);

  useEffect(() => {
    if (discoverContext?.baseUrl) {
      loadContextPage('explore', discoverContext, { page: 1 });
    }
  }, [discoverMoviePageSize]);

  useEffect(() => {
    if (discoverMode === 'people' && tmdbQuery.trim()) {
      searchDiscoverPeople({ page: 1, reset: false });
    }
  }, [discoverPeoplePageSize]);

  useEffect(() => {
    if (discoverMode === 'keywords' && tmdbQuery.trim()) {
      searchDiscoverKeywords({ page: 1, reset: false });
    }
  }, [discoverKeywordPageSize]);

  useEffect(() => {
    if (pickContext?.baseUrl) {
      loadContextPage('pick', pickContext, { page: 1 });
    }
  }, [pickMoviePageSize]);

  useEffect(() => {
    if (!discoverContext) return;
    if (['related', 'movie', 'person-awards'].includes(discoverContext.type)) return;
    const criteriaKey = discoverContext.type === 'collection'
      ? JSON.stringify(finiteDiscoverQuery('collection'))
      : discoverCriteriaKey();
    if (discoverContext.criteriaKey === criteriaKey) return;
    if (['person', 'keyword'].includes(discoverContext.type) && discoverContext.baseUrl && discoverContext.relationshipValue) {
      const query = relationshipQuery(discoverContext.type, discoverContext.relationshipValue);
      const hasRefinements = query.groups.some((group) => group.type !== discoverContext.type)
        || discoverSort !== 'auto'
        || (discoverSearchKind === 'advanced' && query.sort.key !== 'auto');
      const nextContext = {
        ...discoverContext,
        owner: hasRefinements
          ? 'advanced'
          : discoverContext.type === 'person' ? 'person-credits' : 'keyword-provider',
        query,
        emptyText: discoverContext.type === 'person'
          ? personFilmographyEmptyText(discoverContext.relationshipValue.label, hasRefinements)
          : discoverContext.emptyText,
        criteriaKey
      };
      loadContextPage('explore', nextContext, { page: 1 });
      return;
    }
    if (discoverContextSourceResults.length) {
      const filteredResults = filterFiniteDiscoverResults(discoverContextSourceResults, discoverContext.type);
      setDiscoverResults(filteredResults);
      setDiscoverLocalPage(1);
      setDiscoverPage(1);
      setDiscoverTotalPages(1);
      setDiscoverTotalResults(filteredResults.length);
      setDiscoverContext((context) => context ? { ...context, criteriaKey } : context);
    }
  }, [discoverContext, discoverContextSourceResults, discoverGenre, discoverCountry, discoverMinVotes, discoverYearFrom, discoverYearTo, discoverMinRating, discoverSort, discoverOwnershipFilter, discoverSearchKind, executedAdvancedQuery]);

  useEffect(() => {
    if (!searchRequest) return;
    if (activeTab === 'browse') {
      loadBrowse({ query: browseQuery });
    } else if (activeTab === 'explore') {
      if (discoverSearchKind === 'people') searchDiscoverPeople({ page: 1, reset: true });
      else if (discoverSearchKind === 'keywords') searchDiscoverKeywords({ page: 1, reset: true });
      else loadDiscover({ append: false, search: tmdbQuery, page: 1 });
    }
  }, [searchRequest]);

  useEffect(() => {
    if (activeTab !== 'browse') return;
    const controller = new AbortController();
    const { signal } = controller;
    setBrowseIndexerLoading(true);
    setBrowseIndexerError('');
    fetchJson('/api/explore/indexers', { signal })
      .then(data => { if (!signal.aborted) setBrowseIndexerOptions(data.indexers || []); })
      .catch(error => { if (!signal.aborted) setBrowseIndexerError(error.message); })
      .finally(() => { if (!signal.aborted) setBrowseIndexerLoading(false); });
    return () => controller.abort();
  }, [activeTab, indexerListAttempt]);

  useEffect(() => {
    if (browseIndexer === 'all' || browseIndexerLoading || browseIndexerError) return;
    if (!browseIndexerOptions.some(indexer => String(indexer.id) === browseIndexer)) {
      browse.reset();
    }
  }, [browseIndexer, browseIndexerOptions, browseIndexerLoading, browseIndexerError]);

  const indexerChoices = useMemo(() => [
    { id: 'all', name: 'All indexers', icon: LayoutGrid },
    ...browseIndexerOptions.map(indexer => ({
      id: String(indexer.id), name: indexer.name, logo: indexerLogos[indexer.name.toLowerCase()]
    }))
  ], [browseIndexerOptions]);
  const selectedBrowseIndexerName = indexerChoices.find(choice => choice.id === browseIndexer)?.name || 'Selected indexer';

  const filteredDiscoverResults = useMemo(() => {
    if (discoverContext?.type === 'related' && discoverOwnershipFilter !== 'all') {
      return discoverResults.filter((movie) => discoverOwnershipFilter === 'owned' ? Boolean(ownedMovieFor(movie, ownership)) : !ownedMovieFor(movie, ownership));
    }
    return discoverResults;
  }, [discoverResults, discoverContext?.type, discoverOwnershipFilter, ownership]);
  const localDiscoverContext = Boolean(discoverContext && !discoverContext.baseUrl);
  const relationshipPageSize = discoverContext?.type === 'related'
    ? Number(discoverContext.pageSize || 20)
    : discoverMoviePageSize;
  const relatedTotal = discoverContext?.type === 'related'
    ? (relatedSummary.key === relationshipSummaryKey(discoverContext)
      ? relatedSummary.total ?? discoverContext.totalResults ?? null
      : discoverContext.totalResults ?? null)
    : null;
  const relatedTotalPages = relatedTotal == null
    ? null : Math.max(1, Math.ceil(relatedTotal / relationshipPageSize));
  const discoverLocalTotalPages = Math.max(1, Math.ceil(filteredDiscoverResults.length / discoverMoviePageSize));
  const safeDiscoverLocalPage = Math.min(discoverLocalPage, discoverLocalTotalPages);
  const discoverLocalPageStart = (safeDiscoverLocalPage - 1) * discoverMoviePageSize;
  const visibleDiscoverResults = localDiscoverContext
    ? filteredDiscoverResults.slice(discoverLocalPageStart, discoverLocalPageStart + discoverMoviePageSize)
    : filteredDiscoverResults;
  const localPickContext = !pickContext?.baseUrl;
  const pickLocalTotalPages = Math.max(1, Math.ceil(pickResults.length / pickMoviePageSize));
  const safePickLocalPage = Math.min(pickLocalPage, pickLocalTotalPages);
  const pickLocalPageStart = (safePickLocalPage - 1) * pickMoviePageSize;
  const gptPickRoot = pickSource === 'chatgpt' && !pickContext && Boolean(gpt.job);
  const visiblePickResults = gptPickRoot ? pickResults : localPickContext
    ? pickResults.slice(pickLocalPageStart, pickLocalPageStart + pickMoviePageSize)
    : pickResults;
  const availabilityMovies = activeTab === 'explore' ? visibleDiscoverResults
    : activeTab === 'browse' ? filteredBrowseRows : visiblePickResults;
  const iptvAvailability = useIPTVMovieAvailability(availabilityMovies.map(movie => movie.tmdb_id), active);
  const exploreMoviePagination = localDiscoverContext && filteredDiscoverResults.length > 0
    ? {
        ariaLabel: 'Local Discover result pagination',
        page: safeDiscoverLocalPage,
        totalPages: discoverLocalTotalPages,
        total: filteredDiscoverResults.length,
        pageStart: discoverLocalPageStart,
        pageEnd: Math.min(discoverLocalPageStart + discoverMoviePageSize, filteredDiscoverResults.length),
        onPageChange: setDiscoverLocalPage
      }
    : discoverResults.length > 0 && !discoverContext
      ? {
          ariaLabel: 'TMDB movie pagination',
          page: discoverPage,
          totalPages: discoverTotalPages,
          total: discoverTotalResults,
          hasPrevious: discoverHasPrevious,
          hasNext: discoverHasNext,
          pageStart: (discoverPage - 1) * discoverMoviePageSize,
          pageEnd: (discoverPage - 1) * discoverMoviePageSize + discoverResults.length,
          summary: discoverTotalLabel || (isRefinedTitleSearch()
            ? `${formatCount(filteredDiscoverResults.length)} matching result${filteredDiscoverResults.length === 1 ? '' : 's'} on this TMDB search page`
            : ''),
          onPageChange: (nextPage) => loadDiscover({ append: false, search: discoverMode === 'search' ? tmdbQuery : '', page: nextPage })
        }
      : discoverContext?.baseUrl
        ? {
            ariaLabel: 'TMDB relationship pagination',
            page: discoverPage,
            totalPages: relatedTotalPages ?? discoverTotalPages,
            total: relatedTotal ?? discoverTotalResults,
            hasPrevious: discoverHasPrevious,
            hasNext: relatedTotalPages == null ? discoverHasNext : discoverPage < relatedTotalPages,
            pageStart: (discoverPage - 1) * relationshipPageSize,
            pageEnd: (discoverPage - 1) * relationshipPageSize + discoverResults.length,
            summary: discoverOwnershipFilter !== 'all'
              ? `${formatCount(filteredDiscoverResults.length)} ${discoverOwnershipFilter} result${filteredDiscoverResults.length === 1 ? '' : 's'} on this TMDB page`
              : '',
            onPageChange: (nextPage) => loadContextPage('explore', discoverContext, { page: nextPage })
          }
        : null;
  const pickMoviePagination = gptPickRoot && gpt.job.accepted_count > 0
    ? { ariaLabel: 'ChatGPT recommendation pagination', page: gpt.job.page,
        totalPages: Math.max(1, Math.ceil(gpt.job.accepted_count / gpt.job.page_size)),
        total: gpt.job.accepted_count, pageStart: (gpt.job.page - 1) * gpt.job.page_size,
        pageEnd: (gpt.job.page - 1) * gpt.job.page_size + pickResults.length,
        onPageChange: gpt.setPage }
    : localPickContext && pickResults.length > 0
    ? {
        ariaLabel: 'Local AI Pick pagination',
        page: safePickLocalPage,
        totalPages: pickLocalTotalPages,
        total: pickResults.length,
        pageStart: pickLocalPageStart,
        pageEnd: Math.min(pickLocalPageStart + pickMoviePageSize, pickResults.length),
        onPageChange: setPickLocalPage
      }
    : pickContext?.baseUrl
      ? {
          ariaLabel: 'AI Pick relationship pagination',
          page: pickContext.page || 1,
          totalPages: pickContext.totalPages || 1,
          total: pickContext.totalResults || pickResults.length,
          pageStart: ((pickContext.page || 1) - 1) * (pickContext.pageSize || 20),
          pageEnd: ((pickContext.page || 1) - 1) * (pickContext.pageSize || 20) + pickResults.length,
          onPageChange: (nextPage) => loadContextPage('pick', pickContext, { page: nextPage })
        }
      : null;

  useEffect(() => {
    if (restoringSnapshotRef.current) { restoringSnapshotRef.current = false; return; }
    setDiscoverLocalPage(1);
  }, [discoverContext?.type, discoverContext?.label, discoverMoviePageSize, discoverOwnershipFilter]);
  useEffect(() => { restoringSnapshotRef.current = false; });

  useEffect(() => {
    setPickLocalPage(1);
  }, [pickContext?.type, pickContext?.label, pickMoviePageSize]);

  const activeDiscoverSelectionMovies = activeTab === 'pick'
    ? pickResults
    : activeTab === 'explore'
      ? filteredDiscoverResults
      : activeTab === 'browse' ? filteredBrowseRows : [];
  const discoverSelectionScope = useMemo(() => {
    if (activeTab === 'browse') {
      return [
        'browse', browseMode, browseQuery.trim(), browseResolution, browseIndexer, browseSort
      ].join('|');
    }
    if (activeTab === 'pick') {
      const contextKey = pickContext
        ? [pickContext.type || '', pickContext.baseUrl || '', pickContext.label || '', pickContext.criteriaKey || ''].join('|')
        : gptPickRoot ? `gpt-job:${gpt.job.id}` : pickResults.map((movie) => movieKey(movie)).join(',');
      return `pick|${contextKey}`;
    }
    return [
      'explore',
      tmdbQuery.trim(),
      discoverList,
      discoverOwnershipFilter,
      discoverCriteriaKey(),
      discoverContext?.type || '',
      discoverContext?.baseUrl || '',
      discoverContext?.label || ''
    ].join('|');
  }, [
    activeTab,
    browseIndexer,
    browseMode,
    browseQuery,
    browseResolution,
    browseSort,
    discoverContext?.baseUrl,
    discoverContext?.label,
    discoverContext?.type,
    discoverCountry,
    discoverGenre,
    discoverList,
    discoverMinRating,
    discoverMinVotes,
    discoverOwnershipFilter,
    discoverSearchKind,
    discoverSort,
    discoverYearFrom,
    discoverYearTo,
    executedAdvancedQuery,
    pickContext,
    gptPickRoot,
    gpt.job?.id,
    pickResults,
    tmdbQuery
  ]);
  const previousDiscoverSelectionScopeRef = useRef(discoverSelectionScope);

  useEffect(() => {
    if (previousDiscoverSelectionScopeRef.current === discoverSelectionScope) return;
    previousDiscoverSelectionScopeRef.current = discoverSelectionScope;
    setSelectedDiscoverByKey(new Map());
  }, [discoverSelectionScope]);

  const selectedDiscoverMovies = useMemo(
    () => [...selectedDiscoverByKey.values()],
    [selectedDiscoverByKey]
  );
  const allDiscoverResultsSelected = (!gptPickRoot || selectedDiscoverByKey.size === gpt.job.accepted_count)
    && activeDiscoverSelectionMovies.length > 0 && activeDiscoverSelectionMovies.every((movie) => {
    const payload = discoverMoviePayload(movie, ownedMovieFor(movie, ownership));
    return selectedDiscoverByKey.has(movieIdentityKey(payload));
  });

  function toggleDiscoverSelection(movie, owned, checked) {
    const payload = discoverMoviePayload(movie, owned);
    const key = movieIdentityKey(payload);
    setSelectedDiscoverByKey((current) => {
      const next = new Map(current);
      if (checked) next.set(key, payload);
      else next.delete(key);
      return next;
    });
  }

  async function selectAllDiscoverResults() {
    if (gptPickRoot) {
      try {
        const total = gpt.job.accepted_count;
        const rows = [];
        for (let page = 1; rows.length < total; page += 1) {
          const next = await fetchJson(`/api/ai/jobs/${gpt.job.id}?page=${page}&page_size=100`);
          rows.push(...next.results.slice(0, total - rows.length));
          if (!next.has_more) break;
        }
        setSelectedDiscoverByKey(new Map(rows.map(movie => { const payload = discoverMoviePayload(movie, ownedMovieFor(movie, ownership)); return [movieIdentityKey(payload), payload]; })));
      } catch (failure) { notify(failure.message, 'error'); }
      return;
    }
    setSelectedDiscoverByKey((current) => {
      const next = new Map(current);
      activeDiscoverSelectionMovies.forEach((movie) => {
        const payload = discoverMoviePayload(movie, ownedMovieFor(movie, ownership));
        next.set(movieIdentityKey(payload), payload);
      });
      return next;
    });
  }

  function deselectAllDiscoverResults() {
    if (gptPickRoot) { setSelectedDiscoverByKey(new Map()); return; }
    setSelectedDiscoverByKey((current) => {
      const next = new Map(current);
      activeDiscoverSelectionMovies.forEach((movie) => {
        const payload = discoverMoviePayload(movie, ownedMovieFor(movie, ownership));
        next.delete(movieIdentityKey(payload));
      });
      return next;
    });
  }

  function clearDiscoverSelection() {
    setSelectedDiscoverByKey(new Map());
  }

  async function openSelectedSourceReview() {
    if (!selectedDiscoverMovies.length) {
      notify?.('Select movies before finding sources.', 'neutral');
      return;
    }
    setSourceReview({ loading: true, rows: [], error: '', title: 'Find sources' });
    try {
      const data = await previewSourceReview(selectedDiscoverMovies.map((movie) => ({
        tmdb_id: movie.tmdb_id || '',
        imdb_id: movie.imdb_id || '',
        title: movie.title,
        year: movie.year,
        poster_url: movie.poster_url || '',
        path: movie.path || ''
      })));
      setSourceReview({
        loading: false,
        rows: data.rows || [],
        blocked: data.blocked || [],
        defaults: data.defaults || {},
        error: '',
        title: 'Find sources'
      });
    } catch (previewError) {
      setSourceReview((current) => ({ ...current, loading: false, error: previewError.message }));
    }
  }

  const tabs = [
    { id: 'explore', label: 'Movies', icon: Compass },
    { id: 'browse', label: 'Browse Providers', icon: Radio },
    { id: 'pick', label: 'Pick My Movie', icon: Bot }
  ];

  function backDiscoverPath() {
    if (!discoverHistory.length) return;
    const previous = discoverHistory[discoverHistory.length - 1];
    restoreDiscoverSnapshot(previous, discoverHistory.slice(0, -1));
  }

  function jumpDiscoverPath(index) {
    const snapshot = discoverHistory[index];
    if (!snapshot) return;
    restoreDiscoverSnapshot(snapshot, discoverHistory.slice(0, index));
  }

  function backPickPath() {
    if (!pickHistory.length) return;
    const previous = pickHistory[pickHistory.length - 1];
    restorePickSnapshot(previous, pickHistory.slice(0, -1));
  }

  function jumpPickPath(index) {
    const snapshot = pickHistory[index];
    if (!snapshot) return;
    restorePickSnapshot(snapshot, pickHistory.slice(0, index));
  }

  function runDiscoverSearch(event) {
    event.preventDefault();
    if (activeTab === 'browse') {
      loadBrowse({ query: browseQuery });
      return;
    }
    if (discoverSearchKind === 'people') {
      searchDiscoverPeople({ page: 1, reset: true });
      return;
    }
    if (discoverSearchKind === 'keywords') {
      searchDiscoverKeywords({ page: 1, reset: true });
      return;
    }
    if (discoverSearchKind === 'advanced') {
      if (querySignature(executedAdvancedQuery) === querySignature(advancedQuery)) {
        loadDiscover({ append: false, search: '', page: 1, force: true });
      } else {
        setExecutedAdvancedQuery(advancedQuery);
        setDiscoverPage(1);
      }
      return;
    }
    setDiscoverPeopleResults([]);
    setDiscoverPeopleError('');
    setDiscoverKeywordResults([]);
    setDiscoverKeywordError('');
    loadDiscover({ append: false, search: tmdbQuery, page: 1 });
  }

  function clearDiscoverSearch() {
    setTmdbQuery('');
    if (discoverSearchKind === 'movies') {
      loadDiscover({ append: false, search: '', page: 1 });
      return;
    }
    discoverAbortRef.current?.abort();
    discoverRequestSeq.current += 1;
    setDiscoverPeopleResults([]);
    setDiscoverPeoplePage(1);
    setDiscoverPeopleTotalPages(1);
    setDiscoverPeopleTotalResults(0);
    setDiscoverPeopleLoading(false);
    setDiscoverPeopleError('');
    setDiscoverKeywordResults([]);
    setDiscoverKeywordPage(1);
    setDiscoverKeywordTotalPages(1);
    setDiscoverKeywordTotalResults(0);
    setDiscoverKeywordLoading(false);
    setDiscoverKeywordError('');
  }

  function clearDiscoverAdvancedSearch() {
    const empty = createEmptyQuery('discover');
    advancedImportedRef.current = true;
    discoverResultIdentityRef.current = '';
    setAdvancedQuery(empty);
    setExecutedAdvancedQuery(empty);
    setDiscoverSearchKind('advanced');
    setTmdbQuery('');
    setDiscoverContext(null);
    setDiscoverContextSourceResults([]);
    setDiscoverHistory([]);
    setDiscoverList('trending_week');
    setDiscoverGenre('');
    setDiscoverCountry('');
    setDiscoverMinVotes('0');
    setDiscoverYearFrom('');
    setDiscoverYearTo('');
    setDiscoverMinRating('0');
    setDiscoverSort('auto');
    setDiscoverOwnershipFilter('all');
    setDiscoverPage(1);
    setExpandedMovieKey('');
  }

  function enterDiscoverSearchMode(nextSearchKind) {
    const previousKind = discoverSearchKind;
    if (nextSearchKind === previousKind) return;
    if (nextSearchKind === 'advanced') {
      if (!advancedImportedRef.current) {
        const imported = normalizeAdvancedQuery({ ...simpleDiscoverQuery, mode: 'advanced' }, 'discover');
        setAdvancedQuery(imported);
        setExecutedAdvancedQuery(imported);
        advancedImportedRef.current = true;
      }
      if (discoverContext) {
        setDiscoverContext(null);
        setDiscoverContextSourceResults([]);
      }
    }
    if (['people', 'keywords'].includes(nextSearchKind)) {
      discoverAbortRef.current?.abort();
      discoverRequestSeq.current += 1;
      setDiscoverLoading(false);
    }
    setDiscoverError('');
    setDiscoverSearchKind(nextSearchKind);
    setDiscoverPeopleLoading(false);
    setDiscoverKeywordLoading(false);
  }

  async function searchDiscoverAdvancedIdentities(type, text, _scope, signal) {
    const endpoint = type === 'person' ? 'people' : 'keywords';
    const data = await fetchJson(`/api/tmdb/${endpoint}/search?q=${encodeURIComponent(text)}&page=1&page_size=20`, { signal });
    return (data.results || []).map((item) => ({
      id: String(item.id || item.tmdb_id),
      label: item.name || item.label
    })).filter((item) => item.id && item.label);
  }

  const searchControls = <>{activeTab !== 'pick' && (
        <form className="workspace-search-form" onSubmit={runDiscoverSearch}>
          {activeTab === 'explore' && discoverSearchKind === 'advanced' ? <AdvancedSearchBuilder
            scope="discover"
            query={advancedQuery}
            onChange={setAdvancedQuery}
            onRun={() => {
              if (querySignature(executedAdvancedQuery) === querySignature(advancedQuery)) loadDiscover({ append: false, search: '', page: 1, force: true });
              else setExecutedAdvancedQuery(advancedQuery);
            }}
            onClearSearch={clearDiscoverAdvancedSearch}
            loading={discoverLoading}
            error={discoverError}
            searchIdentities={searchDiscoverAdvancedIdentities}
            options={{
              genre: discoverGenres.filter((item) => item.value).map((item) => ({ id: item.value, label: item.label })),
              language: discoverLanguageOptions.filter((item) => item.value).map((item) => ({ id: item.value, label: item.label })),
              country: discoverCountryOptions.filter((item) => item.value).map((item) => ({ id: item.value, label: item.label })),
              movie_list: userLists.filter((list) => !list.system_type).map((list) => ({ id: String(list.id), label: list.name }))
            }}
          /> : <SearchField className="discover-main-search" clearLabel="Clear Discover search"
            onClear={activeTab === 'explore' && tmdbQuery ? clearDiscoverSearch : undefined}>
            <Search size={17} />
            <Input
              value={activeTab === 'browse' ? browseQuery : tmdbQuery}
              onChange={(event) => (activeTab === 'browse' ? setBrowseQuery : setTmdbQuery)(event.target.value)}
              placeholder={activeTab === 'browse'
                ? 'Search movie indexers...'
                : discoverSearchKind === 'people'
                  ? 'Search TMDB people...'
                  : discoverSearchKind === 'keywords'
                    ? 'Search TMDB keywords...'
                    : 'Search TMDB movies...'}
              aria-label={activeTab === 'browse'
                ? 'Search movie indexers'
                : discoverSearchKind === 'people'
                  ? 'Search TMDB people'
                  : discoverSearchKind === 'keywords'
                    ? 'Search TMDB keywords'
                    : 'Search TMDB movies'}
            />
          </SearchField>}      {activeTab === 'explore' && (
            <SearchModeSelect
              value={discoverSearchKind}
              onChange={(event) => enterDiscoverSearchMode(event.target.value)}
              aria-label="TMDB search type"
            >
              <option value="movies">Movies</option>
              <option value="people">People</option>
              <option value="keywords">Keywords</option>
              <option value="advanced">Advanced</option>
            </SearchModeSelect>
          )}
          <Button variant={activeTab === 'explore' && discoverSearchKind === 'advanced' ? 'ai' : 'primary'}
            type="submit"
            className={cx('discover-search-submit', activeTab === 'explore' && discoverSearchKind === 'advanced' && 'advanced-search-submit')}
            disabled={activeTab === 'browse' ? browseLoading : discoverLoading || discoverPeopleLoading || discoverKeywordLoading}
          >
            {(activeTab === 'browse' ? browseLoading : discoverLoading || discoverPeopleLoading || discoverKeywordLoading) ? <Loader2 size={15} className="spin" /> : <Search size={15} />}
            Search
          </Button>
        </form>
      )}

{activeTab === 'pick' && (<form className="workspace-search-form pick-prompt-panel" onSubmit={askPickMyMovie}>
            <div>
              <p className="screen-kicker">{ai.provider === 'chatgpt' ? 'ChatGPT curator' : 'Local AI curator'}</p>
              <h3>Describe what you want to watch</h3>
              <p>Use a mood, memory, actor, era, half-remembered plot, or a specific kind of night.</p>
            </div>
            <Textarea aria-label="Describe what you want to watch"
              value={pickPrompt}
              onChange={(event) => { setPickPrompt(event.target.value); setPickDraftEdits(current => ({ ...current, promptEdited: true })); }}
              onKeyDown={(event) => {
                if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') askPickMyMovie(event);
              }}
              placeholder="Something funny but a little sad, maybe an indie movie with a warm ending..."
              rows={3}
            />
            {!ai.config ? <p className="discover-inline-status" role={ai.error ? 'alert' : 'status'}>
              {ai.error ? <>Couldnâ€™t load AI settings. <a href="/settings">Open Settings to retry.</a></> : 'Loading AI settingsâ€¦'}
            </p> : !ai.feature('F1')?.ready && <p className="discover-inline-status discover-inline-error" role="alert">
              Finish setting up {ai.provider === 'chatgpt' ? 'ChatGPT' : 'Ollama'} in <a href="/settings">AI Settings</a>.
            </p>}
            <div className="pick-prompt-actions">
            {ai.provider === 'chatgpt' && <label className="pick-count-field"><span>Count</span>
              <Input aria-label="Recommendation count for this request" type="text" inputMode="numeric" pattern="[0-9]+" value={pickCount}
                placeholder={ai.config?.chatgpt?.recommendation_count || '15'} onChange={event => { setPickCount(event.target.value); setPickDraftEdits(current => ({ ...current, countEdited: true })); }} />
            </label>}
            <Button variant="ai" type="submit"  formNoValidate={ai.provider === 'chatgpt' && ['stop', 'continue', 'review'].includes(gptPickAction.kind)} disabled={!ai.config || (ai.provider === 'chatgpt'
              ? gpt.busy || gptPickAction.kind !== 'stop' && !ai.feature('F1')?.ready : pickLoading)}>
              {ai.provider === 'chatgpt' && gptPickAction.kind === 'stop' ? <X size={15} />
                : pickLoading || gpt.busy ? <Loader2 size={15} className="spin" /> : <Bot size={15} />}
              {ai.provider === 'chatgpt' ? gptPickAction.label : 'Ask AI'}
            </Button>
            {ai.provider === 'chatgpt' && gpt.job && <Button type="button"  disabled={gpt.busy || jobIsRunning(gpt.job)} onClick={gpt.newSession}>New conversation</Button>}
            </div>
            {pickSource !== 'chatgpt' && pickModel && <p className="discover-inline-status"><CheckCircle2 size={15} /> Results from {pickModel}</p>}
            {pickError && <p className="discover-inline-status discover-inline-error"><AlertTriangle size={15} /> {pickError}</p>}
          </form>)}</>;
  const filterControls = <>{activeTab === 'explore' && <>{discoverContext?.type === 'related' && <div className="workspace-filter-grid">
            <div className="related-source-selector" aria-label="Related movie sources">
              {[['all', 'All'], ['recommendations', 'Recommended'], ['similar', 'Similar']].map(([source, label]) => <button type="button" key={source} aria-pressed={discoverContext.relationshipSource === source} onClick={() => selectRelationshipSource(source)}>{label}</button>)}
            </div>
            <Select aria-label="Library ownership" value={discoverOwnershipFilter} onChange={(event) => setDiscoverOwnershipFilter(event.target.value)}>
              <option value="all">All movies</option><option value="owned">Owned</option><option value="unowned">Not owned</option>
            </Select>
            {discoverContext.sourceLimit && <span className="discover-related-limit" role="status">
              Browse limit: up to {formatCount(discoverContext.sourceLimit)} per source.
              {relatedTotal != null ? ` Total: ${formatCount(relatedTotal)} movies.` : ''}
              {relatedSummary.key === relationshipSummaryKey(discoverContext) && relatedSummary.loading && relatedTotal == null ? ' Counting totalâ€¦' : ''}
              {relatedSummary.key === relationshipSummaryKey(discoverContext) && relatedSummary.error && relatedTotal == null ? ` ${relatedSummary.error}` : ''}
            </span>}
            {relatedSummary.key === relationshipSummaryKey(discoverContext) && relatedSummary.error && relatedTotal == null
              && <Button size="compact" type="button"  onClick={() => loadRelationshipSummary(discoverContext)}>Retry count</Button>}
            {discoverError && <Button size="compact" type="button"  onClick={() => loadRelatedContext(discoverContext)}>Retry</Button>}
          </div>}
          {discoverSearchKind === 'movies' && !['related', 'movie', 'person-awards'].includes(discoverContext?.type) && <div className="workspace-filter-grid">
            <>
            <Select aria-label="Discover feed" value={discoverList} onChange={(event) => selectDiscoverList(event.target.value)}>
              {discoverLists.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
            </Select>
            <Select aria-label="Library ownership" value={discoverOwnershipFilter} onChange={(event) => setDiscoverOwnershipFilter(event.target.value)}>
              <option value="all">All movies</option>
              <option value="owned">Owned</option>
              <option value="unowned">Not owned</option>
            </Select>
            <CatalogMetadataFilters genres={discoverGenres} countries={discoverCountryOptions} sortLabel="Sort Discover results"
              values={{ genre: discoverGenre, sort: discoverSort, country: discoverCountry, minVotes: discoverMinVotes, yearFrom: discoverYearFrom, yearTo: discoverYearTo, minRating: discoverMinRating }}
              yearError={discoverYearDraft.error} yearErrorId={`${filterNoticeId}-error`}
              onChange={(key, value) => {
                const setters = { genre: setDiscoverGenre, sort: setDiscoverSort, country: setDiscoverCountry, minVotes: setDiscoverMinVotes, yearFrom: setDiscoverYearFrom, yearTo: setDiscoverYearTo, minRating: setDiscoverMinRating };
                setDiscoverCriterion(setters[key], value, key === 'sort' ? 'auto' : ['minVotes', 'minRating'].includes(key) ? '0' : '');
              }} />
            {hasAdvancedDiscoverCriteria() && (
              <Button type="button" className="discover-toolbar-icon-button" onClick={resetDiscoverCriteria} disabled={discoverLoading} aria-label="Reset Discover filters" title="Reset filters">
                <X size={17} />
              </Button>
            )}
            <Button type="button" className="discover-toolbar-icon-button" onClick={() => loadDiscover({ append: false, search: discoverMode === 'search' ? tmdbQuery : '' })} disabled={discoverLoading || !discoverYearDraft.ready} aria-label="Refresh Discover results" title="Refresh">
              <RefreshCcw size={17} />
            </Button>
            </>
          </div>}</>}{activeTab === 'browse' && (<div className="workspace-filter-grid">
            <Select aria-label="Indexer quality" value={browseResolution} onChange={(event) => setBrowseResolution(event.target.value)}>
              <option value="all">All qualities</option>
              <option value="4K">4K</option>
              <option value="1080p">1080p</option>
              <option value="720p">720p</option>
              <option value="480p">480p</option>
              <option value="Unknown">Unknown</option>
            </Select>
            <Select aria-label="Sort indexer results" value={browseSort} onChange={(event) => setBrowseSort(event.target.value)}>
              <option value="seeders-desc">Seeders most</option>
              <option value="posted-desc">Recently posted</option>
              <option value="quality-desc">Quality best</option>
              <option value="year-desc">Year newest</option>
              <option value="title-asc">Title A-Z</option>
            </Select>

            <Button type="button"  onClick={() => loadBrowse({ query: '', force: true })} disabled={browseLoading}>
              {browseLoading && browseMode === 'latest' ? <Loader2 size={15} className="spin" /> : <Radio size={15} />} Load latest
            </Button>
            <span className="discover-count">
              {browseMode === 'search' ? `Search: ${browse.view.query} / ${selectedBrowseIndexerName} - ` : browseMode === 'latest' ? `Latest / ${selectedBrowseIndexerName} - ` : ''}
              {formatCount(filteredBrowseRows.length)} movies
              {browseHiddenCount > 0 ? `, ${formatCount(browseHiddenCount)} without TMDB details` : ''}
              {browseIndexerLoading ? ', loading sources' : ''}
            </span>
            <Button type="button"  onClick={() => loadBrowse({ query: browse.view.query, force: true })} disabled={browseLoading || (!browseQuery.trim() && browseMode !== 'latest' && !browseHasLoaded)}>
              {browseLoading ? <Loader2 size={15} className="spin" /> : <RefreshCcw size={15} />} Refresh
            </Button>
          </div>)}</>;
  const loadedCount = activeTab === 'browse' ? filteredBrowseRows.length : activeTab === 'pick' ? pickResults.length : discoverSearchKind === 'people' ? discoverPeopleResults.length : discoverSearchKind === 'keywords' ? discoverKeywordResults.length : filteredDiscoverResults.length;
  const selectionControls = (activeTab !== 'explore' || ['movies', 'advanced'].includes(discoverSearchKind)) && (loadedCount > 0 || selectedDiscoverMovies.length > 0) ? <WorkspaceSelectionBar className="discover-bulk-selection" selectedCount={selectedDiscoverMovies.length} allSelected={allDiscoverResultsSelected}
      selectAllLabel={gptPickRoot ? `Select all ${formatExactCount(gpt.job.accepted_count)} verified results` : 'Select all results'}
      label={activeTab === 'browse' ? 'Select all browse indexer results' : activeTab === 'pick' ? 'Select all AI pick results' : 'Select all discover results'}
      onToggleAll={checked => checked ? selectAllDiscoverResults() : deselectAllDiscoverResults()} onSelectAll={selectAllDiscoverResults} onClear={clearDiscoverSelection}>
      <Button size="compact" type="button"  onClick={() => setListEditorTarget({ bulkItems: selectedDiscoverMovies })}><CirclePlus size={13}/> Add to list</Button>
      <Button variant="source" size="compact" type="button"  onClick={openSelectedSourceReview}><Search size={13}/> Find sources</Button>
    </WorkspaceSelectionBar> : null;
  return (
    <section className="discover-workspace" aria-label="Discover Movies">

      <WorkspaceChrome navigation={mediaNavigation || <SectionTabs className="" role="tablist" aria-label="Discover tools">
        {tabs.map((tab) => {
          const Icon = tab.icon;
          return (
            <SectionTab
              type="button"
              key={tab.id}
              className={cx(activeTab === tab.id && 'discover-tab-active')}
              onClick={() => setActiveTab(tab.id)}
            >
              <Icon size={16} /> {tab.label}
            </SectionTab>
          );
        })}
      </SectionTabs>}>

      {activeTab === 'browse' && <SectionTabs variant="inline" role="tablist" aria-label="Provider types">
        <SectionTab type="button" role="tab" active aria-selected="true"><Layers size={16}/> Indexers</SectionTab>
        <SectionTab type="button" role="tab" disabled aria-selected="false"><LockKeyhole size={14}/> Streaming Services</SectionTab>
      </SectionTabs>}
      <WorkspaceControls key={activeTab} autoCollapseKey={expandedMovieKey} expanded={Boolean(controlsExpandedByTab[activeTab])} onExpandedChange={expanded => setControlsExpandedByTab(current => ({ ...current, [activeTab]: expanded }))} search={searchControls} filters={filterControls} selection={selectionControls} loadedCount={activeTab === 'browse' && feedSummary ? null : loadedCount} selectedCount={selectedDiscoverMovies.length}
        summary={activeTab === 'browse' ? feedSummary : activeTab === 'explore' && discoverSearchKind === 'movies' ? additionalFilterSummary.join(' · ') : undefined}
        actions={activeTab === 'browse' && browse.view.pending && <Button type="button" size="compact" onClick={browse.reveal}>
          {browse.newCount ? `Show ${browse.newCount} new movie${browse.newCount === 1 ? '' : 's'}` : 'Show updated releases'}
        </Button>}
        notice={activeTab === 'explore' ? discoverSearchKind === 'movies' && !discoverYearDraft.ready && <span id={`${filterNoticeId}-error`} className="year-draft-error" role={discoverYearDraft.error ? 'alert' : 'status'}>{discoverYearDraft.error || 'Complete the year range to refresh results.'}</span> : activeTab === 'pick' && pickSource !== 'chatgpt' && (pickError || pickLoading) ? <span role={pickError ? 'alert' : 'status'}>{pickError || 'Finding recommendationsâ€¦'}</span> : null}/>
      </WorkspaceChrome>

      {activeTab === 'browse' && <IconChoicePicker label="Indexer picker" groupLabel="Configured indexers"
        prompt="Choose an indexer" expanded={pickerExpanded} onExpandedChange={setPickerExpanded}
        options={indexerChoices} selectedId={browseHasLoaded ? browseIndexer : null}
        onChoose={source => loadBrowse({ source, query: '' })}>
        {browseIndexerLoading && !browseIndexerOptions.length && <WorkspaceEmptyState size="compact" role="status" title="Loading indexers…"/>}
        {browseIndexerError && <WorkspaceEmptyState size="compact" role="alert" title="Could not load indexers."
          description={browseIndexerError} actions={<Button type="button" size="compact" onClick={() => setIndexerListAttempt(attempt => attempt + 1)}>Retry</Button>}/>}
        {!browseIndexerLoading && !browseIndexerError && !browseIndexerOptions.length &&
          <WorkspaceEmptyState size="compact" title="No enabled indexers." description="Configure an enabled indexer in Prowlarr."/>}
      </IconChoicePicker>}

      {activeTab === 'explore' && (
        <section className="discover-panel">
          <WorkspacePathBar
            ariaLabel="Discovery path"
            history={discoverHistory}
            currentLabel={discoverContext?.label}
            resetLabel="Discover Home"
            onBack={backDiscoverPath}
            onReset={resetDiscoverPath}
            onCrumb={jumpDiscoverPath}
          />


          {discoverSearchKind === 'people' ? (
            <PaginatedDiscoverResults pagination={{
              ariaLabel: 'TMDB People search pagination',
              page: discoverPeoplePage,
              totalPages: discoverPeopleTotalPages,
              total: discoverPeopleTotalResults,
              pageStart: (discoverPeoplePage - 1) * discoverPeoplePageSize,
              pageEnd: (discoverPeoplePage - 1) * discoverPeoplePageSize + discoverPeopleResults.length,
              onPageChange: (nextPage) => searchDiscoverPeople({ page: nextPage, reset: false })
            }}>
              <PeopleSearchResults
                loading={discoverPeopleLoading}
                error={discoverPeopleError}
                people={discoverPeopleResults}
                onOpenFilmography={openSearchedPersonFilmography}
                gridRef={discoverPeopleGridRef}
              />
            </PaginatedDiscoverResults>
          ) : discoverSearchKind === 'keywords' ? (
            <PaginatedDiscoverResults pagination={{
              ariaLabel: 'TMDB keyword search pagination',
              page: discoverKeywordPage,
              totalPages: discoverKeywordTotalPages,
              total: discoverKeywordTotalResults,
              pageStart: (discoverKeywordPage - 1) * discoverKeywordPageSize,
              pageEnd: (discoverKeywordPage - 1) * discoverKeywordPageSize + discoverKeywordResults.length,
              onPageChange: (nextPage) => searchDiscoverKeywords({ page: nextPage, reset: false })
            }}>
              <KeywordSearchResults
                loading={discoverKeywordLoading}
                error={discoverKeywordError}
                keywords={discoverKeywordResults}
                onOpenKeyword={openSearchedKeywordMovies}
                gridRef={discoverKeywordGridRef}
              />
            </PaginatedDiscoverResults>
          ) : <PaginatedDiscoverResults pagination={exploreMoviePagination}>
          <DiscoverResultGrid
            error={discoverResults.length ? '' : discoverError}
            loading={discoverLoading && !discoverResults.length}
            gridRef={discoverMovieGridRef}
            emptyText={discoverOwnershipFilter === 'owned'
              ? 'No owned movies match this TMDB result page.'
              : discoverOwnershipFilter === 'unowned'
                ? 'No movies missing from the library match this TMDB result page.'
                : discoverContext?.emptyText || 'No TMDB movies match this view.'}
            emptyHint={discoverContext?.type === 'collection'
              ? discoverContext.sourceCount
                ? 'Adjust or clear the active Discover filters.'
                : 'TMDB returned no collection members for this collection.'
              : undefined}
          >
            {visibleDiscoverResults.map((movie, index) => {
              const owned = ownedMovieFor(movie, ownership);
              const details = detailsCache[movieDetailsCacheKey(movie, owned)] || null;
              const collectionView = getCollectionView(details);
              return (
                <DiscoverMovieCard
                  iptvAvailability={iptvAvailability}
                  key={`${movie.tmdb_id || movie.title}-${movie.year}-${index}`}
                  movie={movie}
                  owned={owned}
                  followed={followed.some((item) => movieKey(item) === movieKey(movie))}
                  expanded={expandedMovieKey === movieKey(movie)}
                  details={details}
                  collection={collectionView.data}
                  collectionStatus={collectionView.status}
                  collectionError={collectionView.error}
                  itemLists={listsForDiscoverMovie(movie, userLists, owned)}
                  watched={listsForDiscoverMovie(movie, userLists, owned).some((list) => list.system_type === 'watched')}
                  watchlisted={listsForDiscoverMovie(movie, userLists, owned).some((list) => list.system_type === 'watchlist')}
                  onToggleWatched={owned ? () => toggleDiscoverSystemList('watched', movie, owned) : undefined}
                  onToggleWatchlist={() => toggleDiscoverSystemList('watchlist', movie, owned)}
                  selected={selectedDiscoverByKey.has(movieIdentityKey(discoverMoviePayload(movie, owned)))}
                  onSelect={(checked) => toggleDiscoverSelection(movie, owned, checked)}
                  onPlay={onPlay}
                  onStream={onStream}
                  streamingAvailable={streamingAvailable}
                  streamingLabel={streamingLabel}
                  onFindTorrent={onFindTorrent}
                  onFollow={onFollow}
                  onTrailer={openTrailer}
                  onToggleDetails={() => toggleMovieDetails(movie, owned)}
                  onPersonBrowse={(role, person) => browsePerson('explore', movie, role, person)}
                  onPersonDiscover={(role, person) => browsePerson('explore', movie, role, person, { fullFilmography: true })}
                  onPersonAwardDiscover={(role, person, award) => browsePersonAwards('explore', movie, role, person, award)}
                  onCollectionBrowse={(collectionItem) => browseCollection('explore', movie, collectionItem)}
                  onCollectionRetry={() => loadMovieCollection(details, { force: true })}
                  onListBrowse={(list) => browseList('explore', movie, list)}
                  onEditLists={() => setListEditorTarget(discoverMoviePayload(movie, owned))}
                  onRemoveFromList={(listId) => removeDiscoverMovieFromList(listId, discoverMoviePayload(movie, owned))}
                  onEditPoster={owned ? () => setPosterEditor({ path: owned.path, title: movie.title }) : undefined}
                  onOpenFileDetails={onOpenFileDetails}
                />
              );
            })}
          </DiscoverResultGrid>
          </PaginatedDiscoverResults>}
        </section>
      )}

      {activeTab === 'browse' && (
        <section className="discover-panel">


          {browseHasLoaded && <h2 className="browse-results-heading">
            {browseMode === 'latest' ? `Latest from ${browseIndexer === 'all' ? 'all indexers' : selectedBrowseIndexerName}` : `Search results from ${selectedBrowseIndexerName}`}
          </h2>}
          {browseError && browse.view.shown && <WorkspaceEmptyState size="compact" role="alert"
            title="Refresh failed. Showing the last successful results." description={browseError}
            actions={<Button type="button" size="compact" onClick={() => loadBrowse({ query: browse.view.query, force: true })}>Retry</Button>}/>}
          {!browseHasLoaded && !browseLoading ? (
            <WorkspaceEmptyState size="regular" className="discover-empty" title="Choose an indexer to see its latest movies."/>
          ) : (
            <DiscoverResultGrid
              gridRef={browse.gridRef}
              error={browse.view.shown ? '' : browseError}
              loading={browseLoading && !browse.view.shown}
              emptyText={browseMode === 'latest' ? `No matching movies in the latest results from ${selectedBrowseIndexerName}.` : `No ${selectedBrowseIndexerName} movies found for this search. Switch to All indexers to search every source.`}
              className="discover-indexer-grid"
            >
              {filteredBrowseRows.map((movie) => {
                const selectedIndex = selectedVariants[movie.parsed_title] || 0;
                const owned = ownedMovieFor(movie, ownership);
                const details = detailsCache[movieDetailsCacheKey(movie, owned)] || null;
                const collectionView = getCollectionView(details);
                return (
                  <IndexerMovieCard
                    iptvAvailability={iptvAvailability}
                    key={`${movie.parsed_title}-${movie.parsed_year}`}
                    movie={movie}
                    selectedIndex={selectedIndex}
                    owned={owned}
                    followed={followed.some((item) => movieKey(item) === movieKey(movie))}
                    expanded={expandedMovieKey === movieKey(movie)}
                    details={details}
                    collection={collectionView.data}
                    collectionStatus={collectionView.status}
                    collectionError={collectionView.error}
                    itemLists={listsForDiscoverMovie(movie, userLists, owned)}
                    watched={listsForDiscoverMovie(movie, userLists, owned).some((list) => list.system_type === 'watched')}
                    watchlisted={listsForDiscoverMovie(movie, userLists, owned).some((list) => list.system_type === 'watchlist')}
                    onToggleWatched={owned ? () => toggleDiscoverSystemList('watched', movie, owned) : undefined}
                    onToggleWatchlist={() => toggleDiscoverSystemList('watchlist', movie, owned)}
                    selected={selectedDiscoverByKey.has(movieIdentityKey(discoverMoviePayload(movie, owned)))}
                    onSelect={(checked) => toggleDiscoverSelection(movie, owned, checked)}
                    notify={notify}
                    onVariantSelect={(index) => setSelectedVariants((state) => ({ ...state, [movie.parsed_title]: index }))}
                    onPlay={onPlay}
                    onStream={onStream}
                    streamingAvailable={streamingAvailable}
                    streamingLabel={streamingLabel}
                    onFindTorrent={onFindTorrent}
                    onTrailer={openTrailer}
                    onToggleDetails={() => toggleMovieDetails(movie, owned)}
                    onPersonBrowse={(role, person) => {
                      setActiveTab('explore');
                      browsePerson('explore', movie, role, person);
                    }}
                    onPersonDiscover={(role, person) => {
                      setActiveTab('explore');
                      browsePerson('explore', movie, role, person, { fullFilmography: true });
                    }}
                    onPersonAwardDiscover={(role, person, award) => browsePersonAwards('browse', movie, role, person, award)}
                    onCollectionBrowse={(collectionItem) => {
                      setActiveTab('explore');
                      browseCollection('explore', movie, collectionItem);
                    }}
                    onCollectionRetry={() => loadMovieCollection(details, { force: true })}
                    onEditLists={() => setListEditorTarget(discoverMoviePayload(movie, owned))}
                    onRemoveFromList={(listId) => removeDiscoverMovieFromList(listId, discoverMoviePayload(movie, owned))}
                    onEditPoster={owned ? () => setPosterEditor({ path: owned.path, title: movie.title }) : undefined}
                    onOpenFileDetails={onOpenFileDetails}
                  />
                );
              })}
            </DiscoverResultGrid>
          )}
        </section>
      )}

      {activeTab === 'pick' && (
        <section className="discover-panel pick-panel-react">
          <AIJobStatus operation={gpt} title="ChatGPT recommendations" inline />
          <WorkspacePathBar
            ariaLabel="Discovery path"
            history={pickHistory}
            currentLabel={pickContext?.label}
            resetLabel="AI Picks"
            onBack={backPickPath}
            onReset={resetPickPath}
            onCrumb={jumpPickPath}
          />


          <PaginatedDiscoverResults pagination={pickMoviePagination}>
          <DiscoverResultGrid
            error={pickError && pickResults.length ? pickError : ''}
            loading={pickLoading && !pickResults.length}
            emptyText={pickContext?.emptyText || (ai.provider === 'chatgpt' ? 'No recommendations yet. Ask ChatGPT for a mood or memory.' : 'No recommendations yet. Ask Ollama for a mood or memory.')}
            gridRef={pickMovieGridRef}
          >
            {visiblePickResults.map((movie) => {
              const owned = ownedMovieFor(movie, ownership);
              const details = detailsCache[movieDetailsCacheKey(movie, owned)] || null;
              const collectionView = getCollectionView(details);
              return (
                <DiscoverMovieCard
                  iptvAvailability={iptvAvailability}
                  key={`${movie.title}-${movie.year}`}
                  movie={movie}
                  reason={movie.reason}
                  owned={owned}
                  followed={followed.some((item) => movieKey(item) === movieKey(movie))}
                  expanded={expandedMovieKey === movieKey(movie)}
                  details={details}
                  collection={collectionView.data}
                  collectionStatus={collectionView.status}
                  collectionError={collectionView.error}
                  itemLists={listsForDiscoverMovie(movie, userLists, owned)}
                  watched={listsForDiscoverMovie(movie, userLists, owned).some((list) => list.system_type === 'watched')}
                  watchlisted={listsForDiscoverMovie(movie, userLists, owned).some((list) => list.system_type === 'watchlist')}
                  onToggleWatched={owned ? () => toggleDiscoverSystemList('watched', movie, owned) : undefined}
                  onToggleWatchlist={() => toggleDiscoverSystemList('watchlist', movie, owned)}
                  selected={selectedDiscoverByKey.has(movieIdentityKey(discoverMoviePayload(movie, owned)))}
                  onSelect={(checked) => toggleDiscoverSelection(movie, owned, checked)}
                  onPlay={onPlay}
                  onStream={onStream}
                  streamingAvailable={streamingAvailable}
                  streamingLabel={streamingLabel}
                  onFindTorrent={onFindTorrent}
                  onFollow={onFollow}
                  onTrailer={openTrailer}
                  onToggleDetails={() => toggleMovieDetails(movie, owned)}
                  onPersonBrowse={(role, person) => browsePerson('pick', movie, role, person)}
                  onPersonAwardDiscover={(role, person, award) => browsePersonAwards('pick', movie, role, person, award)}
                  onCollectionBrowse={(collectionItem) => browseCollection('pick', movie, collectionItem)}
                  onCollectionRetry={() => loadMovieCollection(details, { force: true })}
                  onListBrowse={(list) => browseList('pick', movie, list)}
                  onEditLists={() => setListEditorTarget(discoverMoviePayload(movie, owned))}
                  onRemoveFromList={(listId) => removeDiscoverMovieFromList(listId, discoverMoviePayload(movie, owned))}
                  onEditPoster={owned ? () => setPosterEditor({ path: owned.path, title: movie.title }) : undefined}
                  onOpenFileDetails={onOpenFileDetails}
                />
              );
            })}
          </DiscoverResultGrid>
          </PaginatedDiscoverResults>
        </section>
      )}

      {listEditorTarget && (
        <ListEditorModal
          item={listEditorTarget.bulkItems ? null : listEditorTarget}
          bulkItems={listEditorTarget.bulkItems || []}
          items={[]}
          lists={userLists}
          onClose={() => setListEditorTarget(null)}
          onCreate={createDiscoverList}
          onAdd={addDiscoverMovieToList}
          onAddBulk={addDiscoverMoviesToList}
        />
      )}
      {sourceReview && (
        <SourceReviewDialog
          state={sourceReview}
          setState={setSourceReview}
          onClose={() => setSourceReview(null)}
          notify={notify}
        />
      )}
      {posterEditor && (
        <PosterEditorModal
          item={posterEditor}
          notify={notify}
          onClose={() => setPosterEditor(null)}
          onSaved={(posterUrl) => updateOwnedPoster(posterEditor.path, posterUrl)}
        />
      )}
    </section>
  );
}

function PeopleSearchResults({ people, loading, error, onOpenFilmography, gridRef }) {
  if (loading) {
    return <div ref={gridRef} className="discover-grid person-search-grid"><div className="person-search-card skeleton-card" /></div>;
  }
  if (error) {
    return <WorkspaceEmptyState size="regular" className="discover-empty"><strong>Could not search people.</strong><span>{error}</span></WorkspaceEmptyState>;
  }
  if (!people.length) {
    return <WorkspaceEmptyState size="regular" className="discover-empty"><strong>Search TMDB people by name.</strong></WorkspaceEmptyState>;
  }
  return (
    <div ref={gridRef} className="discover-grid person-search-grid">
      {people.map((person) => (
        <PersonSearchCard
          key={person.tmdb_id}
          person={person}
          meta={person.known_for_department || 'TMDB person'}
          knownFor={person.known_for}
          roles={['actor', 'director', 'writer']}
          onOpenFilmography={onOpenFilmography}
        />
      ))}
    </div>
  );
}

function KeywordSearchResults({ keywords, loading, error, onOpenKeyword, gridRef }) {
  if (loading) {
    return <div ref={gridRef} className="discover-grid keyword-search-grid"><div className="keyword-search-card skeleton-card" /></div>;
  }
  if (error) {
    return <WorkspaceEmptyState size="regular" className="discover-empty"><strong>Could not search TMDB keywords.</strong><span>{error}</span></WorkspaceEmptyState>;
  }
  if (!keywords.length) {
    return <WorkspaceEmptyState size="regular" className="discover-empty"><strong>Search TMDB keywords by name.</strong><span>Select a keyword identity to discover its movies.</span></WorkspaceEmptyState>;
  }
  return (
    <div ref={gridRef} className="discover-grid keyword-search-grid">
      {keywords.map((keyword) => (
        <KeywordSearchCard
          key={keyword.tmdb_id}
          keyword={keyword}
          scope="discover"
          onOpen={onOpenKeyword}
        />
      ))}
    </div>
  );
}



function IndexerMovieCard({
  iptvAvailability,
  movie,
  selectedIndex,
  owned,
  followed,
  expanded,
  details,
  collection,
  collectionStatus,
  collectionError,
  itemLists,
  notify,
  onVariantSelect,
  onPlay,
  onStream,
  streamingAvailable,
  streamingLabel,
  onFindTorrent,
  onTrailer,
  onToggleDetails,
  onPersonBrowse,
  onPersonDiscover,
  onPersonAwardDiscover,
  onCollectionBrowse,
  onCollectionRetry,
  onEditLists,
  onRemoveFromList,
  onEditPoster,
  onOpenFileDetails,
  watched,
  watchlisted,
  onToggleWatched,
  onToggleWatchlist,
  selected,
  onSelect
}) {
  const lowQuality = owned && isLowQuality(owned.resolution);
  const variants = sortTorrentVariants(movie.variants || []);
  const selectedVariant = variants[selectedIndex] || variants[0] || {};
  const ownedItem = owned?.canonical_card || owned?.library_item || owned || {};
  const baseDisplayMovie = owned?.poster_url ? { ...movie, poster_url: owned.poster_url } : movie;
  const awardIdentity = ownedItem.canonical_metadata?.accepted ? ownedItem.canonical_metadata : baseDisplayMovie;
  const awardCounts = useMovieAwardCounts(awardIdentity, {enabled:Boolean(awardIdentity.tmdb_id || awardIdentity.imdb_id)});
  const languageView = useTransientMovieLanguage({ movie: baseDisplayMovie, details, expanded });
  const displayMovie = languageView.displayMovie;
  const displayDetails = languageView.displayDetails;
  const displayCollection = languageView.isArabic && displayDetails?.collection?.id
    ? { ...(collection || {}), ...displayDetails.collection }
    : collection;

  return (
    <UnifiedMovieCard ratingsIdentity={awardIdentity}
      availability={Number(movie.tmdb_id) > 0
        ? <IPTVAvailabilityBadge movie={movie} providers={iptvAvailability?.providers} onStream={onStream} /> : undefined}
      className={cx('indexer-card', 'movie-awards-consumer', expanded && 'discover-card-expanded')}
      awardCounts={awardCounts}
      title={displayMovie.title}
      year={displayMovie.year}
      posterUrl={displayMovie.poster_url}
      backdropUrl={displayDetails?.backdrop_url || displayMovie.backdrop_url || displayMovie.poster_url}
      rating={displayMovie.tmdb_rating}
      voteCount={formatVoteCount(displayMovie.tmdb_vote_count, { includeLabel: expanded })}
      chips={(displayMovie.genres || []).slice(0, 2)}
      mutedChips={[
        selectedVariant.resolution || movie.best_resolution,
        selectedVariant.indexer,
        movie.posted_at ? `Posted ${new Date(movie.posted_at).toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })}` : '',
        owned ? getCompactQualityLabel(ownedItem) : ''
      ]}
      statusLabel={owned ? (lowQuality ? 'Upgrade candidate' : '') : `${formatCount(selectedVariant.seeders)} seeders`}
      statusTone={owned ? (lowQuality ? 'warning' : 'neutral') : 'neutral'}
      following={followed}
      ownedBadge={Boolean(owned)}
      expanded={expanded}
      onToggle={onToggleDetails}
      showPlayOverlay={Boolean(owned)}
      onPlay={owned?.path ? () => onPlay(owned.path) : undefined}
      cornerControls={(
        <>
          <PosterStateControls
            title={displayMovie.title}
            watched={watched}
            watchlisted={watchlisted}
            onToggleWatched={owned ? onToggleWatched : undefined}
            onToggleWatchlist={onToggleWatchlist}
          />
          <PosterEditButton title={displayMovie.title} onEdit={owned ? onEditPoster : undefined} />
          <SelectionCheckbox
            className="discover-selection-checkbox"
            checked={Boolean(selected)}
            onChange={onSelect}
            label={`Select ${displayMovie.title}`}
          />
        </>
      )}
      expandedBody={expanded ? (
        <MovieExpandedCuration
          movie={displayMovie}
          details={displayDetails}
          collection={displayCollection}
          collectionStatus={collectionStatus}
          collectionError={collectionError}
          itemLists={itemLists}
          onCollectionBrowse={onCollectionBrowse}
          onCollectionRetry={onCollectionRetry}
          onEditLists={onEditLists}
          onRemoveFromList={onRemoveFromList}
        />
      ) : null}
      expandedFooter={expanded ? (
        <MovieExpandedDetails
          movie={displayMovie}
          details={displayDetails}
          onPersonBrowse={onPersonBrowse}
          onPersonDiscover={onPersonDiscover}
          onPersonAwardDiscover={onPersonAwardDiscover}
        />
      ) : null}
    >
      {expanded && (
        <>
          <MovieLanguageToggle {...languageView.toggleProps} />
          <div className="variant-stack" aria-label={`Available releases for ${displayMovie.title}`}>
            {variants.map((variant, index) => (
              <button
                type="button"
                key={`${variant.title}-${index}`}
                className={cx('variant-option', index === selectedIndex && 'variant-option-active')}
                onClick={() => onVariantSelect(index)}
              >
                <strong>{variant.resolution || 'Unknown'}</strong>
                <span><span className="torrent-seeders">Seeders {formatCount(variant.seeders)}</span></span>
                <span>{variant.size_human || '?'}</span>
                <small>{variant.indexer || 'Unknown tracker'}</small>
              </button>
            ))}
          </div>
          <p className="movie-card-plot discover-plot-visible" dir={languageView.isArabic ? 'rtl' : undefined}>
            {displayMovie.summary || displayMovie.plot || 'No plot summary is available yet.'}
          </p>
          <div className="indexer-action-row indexer-action-row-expanded">
            <div className="indexer-selected-meta">
              <strong>{formatCount(selectedVariant.seeders)} seeders</strong>
              <span>{selectedVariant.indexer || 'Unknown tracker'}</span>
              <small>{selectedVariant.size_human || '?'}</small>
            </div>
            <TorrentActions
              variant={selectedVariant}
              movieTitle={movie.title || movie.parsed_title}
              movieYear={movie.year || movie.parsed_year}
              tmdbId={movie.tmdb_id || ''}
              imdbId={movie.imdb_id || ''}
              upgrade={Boolean(lowQuality)}
              notify={notify}
              primary
            />
            {owned ? (
              <>
                <Button variant="play" type="button"  onClick={() => onPlay(owned.path)}>
                  <Play size={15} /> Play
                </Button>
                <OwnedFileDetailsButton owned={owned} onOpenFileDetails={onOpenFileDetails} />
              </>
            ) : streamingAvailable ? (
              <StreamButton type="button"  onClick={() => onStream(movie)}>
                 {streamingLabel}
              </StreamButton>
            ) : null}
            {lowQuality ? (
              <Button type="button"  onClick={() => onFindTorrent(movie, true)}>
                <Wand2 size={15} /> Find upgrade
              </Button>
            ) : (
              <Button type="button"  onClick={() => onFindTorrent(movie)}>
                <Search size={15} /> Find sources
              </Button>
            )}
            <Button type="button"  onClick={() => onTrailer(movie)}>
              <Film size={15} /> Trailer
            </Button>
            <MovieReviewsButton movie={displayMovie} />
            <MoviePlotDetailsButton movie={displayMovie} />
          </div>
          <MovieExpandedFacts movie={displayMovie} details={displayDetails} />
        </>
      )}
    </UnifiedMovieCard>
  );
}
