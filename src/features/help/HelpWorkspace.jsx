import { ActionLink } from '../../components/ui/Button.jsx';
import { ExternalLink } from 'lucide-react';

const manualSections = [
  {
    "key": "quick-start",
    "title": "Quick Start",
    "summary": "Choose the parts of CP you use: local Movies, native TV, IPTV, discovery, or downloads. Each has its own setup and library rules.",
    "details": [
      {
        "title": "Set up your libraries",
        "items": [
          "Add existing movie folders under Settings → Library Locations and save. Keep incomplete downloads outside finished library folders.",
          "For local series, enable Native TV library, enter TV library roots, and Save TV settings. IPTV accounts belong under IPTV Providers.",
          "Add optional services as needed. Save each settings panel, then use its connection test; a saved value alone does not prove the service is reachable."
        ]
      },
      {
        "title": "Understand the boundaries",
        "items": [
          "Movie Library and TV Library describe your local files. Discover can show titles you do not own. IPTV remains a separate provider catalog.",
          "TMDB adds identities and metadata; Plex is optional. Prowlarr supplies torrent search, and embedded qBittorrent handles CP-managed transfers.",
          "AI is optional. Choose ChatGPT or Ollama explicitly; local file browsing does not require an AI provider."
        ]
      },
      {
        "title": "If something is missing",
        "items": [
          "Check the appropriate library roots, enabled features, and Ready or error messages in Settings first.",
          "Use Maintenance for unresolved identities. A file existing on disk is not the same as a verified Movie or TV match.",
          "Do not add temporary torrent folders as finished library roots or assume an incomplete transfer is ready to play."
        ]
      }
    ]
  },
  {
    "key": "home-dashboard",
    "title": "Home dashboard",
    "summary": "Home brings together library health, Continue Watching, trailers, movie discovery, and followed movies.",
    "details": [
      {
        "title": "Browse and resume",
        "items": [
          "Continue Watching opens on All. Choose Movies, Shows or Channels to filter the row. A local movie opens its saved file. A local show keeps its current episode action.",
          "Resume returns to the saved time on the original source when seeking is supported. Reopen on a provider opens the same title or episode in its original player. Watch live tunes the channel to its current broadcast.",
          "Trending movies, upcoming titles, and trailers lead into details and discovery. Their presence does not mean you own a playable copy.",
          "Health counts link to Maintenance so you can investigate duplicates, low quality, unmatched files, and identity review."
        ]
      },
      {
        "title": "Followed movies",
        "items": [
          "Follow a wanted movie to check release availability through trusted release indexers. Following a movie does not automatically download it.",
          "Review available sources before submitting downloads. TMDB release information and a usable torrent are different things.",
          "A movie appearing in the accepted local library can be reconciled with Following; an IPTV listing alone does not make it owned."
        ]
      },
      {
        "title": "Troubleshooting",
        "items": [
          "Unavailable external feeds can leave saved suggestions or an error with a retry action. Check that integration before changing your library.",
          "A library health warning is information, not permission to remove files.",
          "Opening a website can add a Reopen card. Only measured playback supplies a time. Remove hides the displayed source, so an older eligible source for the same title can appear."
        ]
      }
    ]
  },
  {
    "key": "library-workspace",
    "title": "Movie Library",
    "summary": "Use Library → Movies to browse accepted movie identities or inspect individual files, then play, organize, or correct them.",
    "details": [
      {
        "title": "Browse and act",
        "items": [
          "Switch between Movie View and File View. Use quality, language, country, location, and metadata filters to narrow the archive.",
          "Open a movie to inspect its copies, choose playback, edit its poster, or find sources and upgrades.",
          "Use bulk selection for supported list, copy, and source-review actions. Watched and Watchlist are separate from file ownership."
        ]
      },
      {
        "title": "Identity and metadata",
        "items": [
          "Accepted identity connects a local file to a specific movie. Review uncertain or conflicting matches in Maintenance before using identity-dependent actions.",
          "Poster changes and local metadata choices do not directly edit Plex metadata.",
          "Check the actual file, quality, audio, and subtitles when comparing copies; matching posters do not prove that two files are interchangeable."
        ]
      },
      {
        "title": "Common mistakes",
        "items": [
          "Use File View and Maintenance when a raw file has not become an accepted movie.",
          "Do not expect wanted titles with no local copy to appear as owned; use Lists or Discover for them.",
          "An incomplete or unverified download must finish the import checks before it becomes a finished library item."
        ]
      }
    ]
  },
  {
    "key": "tv-library",
    "title": "TV Library and identity",
    "summary": "Native TV keeps series, seasons, episodes, local versions, and watch progress separate from Movies and IPTV Series.",
    "details": [
      {
        "title": "Get local episodes into TV",
        "items": [
          "Enable Native TV library and save TV library roots in Settings. Use Find new TV folders to discover supported files.",
          "Review unresolved folders and episode files in Maintenance → TV Identity. Assign the correct show, then Scan assigned TV files.",
          "Discovery can accept a sufficiently clear match; ambiguous show identity or episode numbering remains for review."
        ]
      },
      {
        "title": "Browse and play",
        "items": [
          "Use Library → TV Shows, open a series and season, then inspect episode ownership and available versions.",
          "Choose an available local version for playback. A series card alone does not mean every episode is on disk.",
          "Episode progress and watched state belong to TV. IPTV Series uses its provider catalog and history instead."
        ]
      },
      {
        "title": "Resolve missing episodes",
        "items": [
          "Check roots, folder assignments, exclusions, scan errors, and unresolved episode matches in TV Identity.",
          "A missing or unavailable version cannot be played merely because its old catalog entry still exists.",
          "Use the review controls for conflicts instead of assigning a different show just to clear the warning."
        ]
      }
    ]
  },
  {
    "key": "movie-lists-workspace",
    "title": "Lists workspace",
    "summary": "Lists → Movies combines owned and wanted titles. Lists → TV Shows keeps TV lists and watch history separate.",
    "details": [
      {
        "title": "Organize titles",
        "items": [
          "Watched and Watchlist are protected system lists; create custom lists for your own selections.",
          "Movie lists can include owned, missing, and upgrade candidates. Use bulk selection, Add to List, Copy selected to a folder, or Find sources where available.",
          "TV lists use TV actions and episode ownership. IPTV My Lists belongs to the selected IPTV provider."
        ]
      },
      {
        "title": "Review before acquisition",
        "items": [
          "Find sources opens a review so you can inspect proposed releases before submitting selected movies.",
          "Set trusted download indexers and download defaults before relying on bulk source selection.",
          "A Watchlist entry or an AI recommendation is not proof that you own the title or that a suitable source exists."
        ]
      },
      {
        "title": "Keep list and file actions separate",
        "items": [
          "Deleting a custom list does not delete its movie files.",
          "Protected Watched and Watchlist lists cannot be managed like ordinary custom lists.",
          "Copying local movies needs real available files; missing titles cannot be copied from metadata alone."
        ]
      }
    ]
  },
  {
    "key": "cleanup-workspace",
    "title": "Library Maintenance workspace",
    "summary": "Maintenance separates Movie cleanup, TV identity, and IPTV review so each action changes the correct catalog.",
    "details": [
      {
        "title": "Movie review",
        "items": [
          "Inspect duplicates, upgrade candidates, unmatched files, and identity conflicts before acting.",
          "Smart Match prepares candidate identities for review. Check the proposed movie and selected files, then explicitly Apply the accepted suggestions.",
          "Use supported rename or removal controls deliberately. Inspect delete previews and their file targets; successful supported removals go to Recycle Bin."
        ]
      },
      {
        "title": "TV and IPTV",
        "items": [
          "TV Identity handles show-folder assignments, episode mapping, scan problems, and exclusions for local TV files.",
          "Maintenance → IPTV selects a provider and exposes metadata review, including the combined Unmatched queue.",
          "A metadata correction does not turn an IPTV stream into a local file or merge TV episodes into the Movie library."
        ]
      },
      {
        "title": "Common mistakes",
        "items": [
          "Do not delete a duplicate before comparing resolution, source, audio, subtitles, and the copies you want to keep.",
          "Do not treat an AI suggestion as a verified identity or assume every matching workflow has the same Apply behavior.",
          "Downloads must finish and pass their import checks; Maintenance is not a way to bypass incomplete transfers."
        ]
      }
    ]
  },
  {
    "key": "discover-workspace",
    "title": "Discover workspace",
    "summary": "Discover separates movie and TV exploration from source availability. It can show metadata for titles that you do not own.",
    "details": [
      {
        "title": "Explore titles and people",
        "items": [
          "Use Movie or TV discovery for the relevant media type. TMDB supplies metadata, posters, cast, filmography, and discovery results when configured.",
          "Open trailers in the in-app trailer modal, inspect details, follow a title, add it to a list, or use the available source actions.",
          "Movie ownership and IPTV availability are different indicators. An unreleased unowned movie does not gain playback or source actions simply by appearing in TMDB."
        ]
      },
      {
        "title": "Find torrent sources",
        "items": [
          "Prowlarr searches configured indexers. Movie source searches use IMDb-first lookup, alternative-title fallback, and progressive per-indexer results.",
          "Review title, year, quality, and source details before submitting. A completed search may still return no acceptable release.",
          "Use the selected qBittorrent mode; source submission should follow CP controls rather than an unexpected empty browser window."
        ]
      },
      {
        "title": "Pick My Movie",
        "items": [
          "Choose an AI provider in Settings, describe what you want, and review the verified recommendations.",
          "ChatGPT requests preserve their account and model and save progress in batches. Continue resumes an eligible paused run; refreshing the page does not start a new run.",
          "For exhaustive factual requests, use AI Control when offered. A creative recommendation request is not a guarantee of a complete filmography."
        ]
      }
    ]
  },
  {
    "key": "tv-follow",
    "title": "TV Following and downloads",
    "summary": "TV Follow and download manages explicit episode targets. It is separate from identifying TV files already on disk and from Movie release alerts.",
    "details": [
      {
        "title": "Preview, save, start",
        "items": [
          "Open a saved series and choose Follow and download. Select the series, season, or episodes and an available Missing, Future, or Upgrade action.",
          "Use Preview targets, inspect readiness and destinations, then Save draft. Only Start begins the saved task’s searching or downloading.",
          "Direct episode/season download review and bulk Download are separate acquisition actions; review their selected targets before confirming."
        ]
      },
      {
        "title": "Track results",
        "items": [
          "Missing searches for existing missing episodes. Future follows new episodes for eligible continuing series. Upgrade checks eligible owned episodes.",
          "Inspect task status, source diagnostics, review requirements, and history. A torrent at 100% still needs verified import before the episode is available.",
          "TV uses its own roots and import checks. Embedded qBittorrent and configured search/indexer settings are needed for managed acquisition."
        ]
      },
      {
        "title": "Cancel deliberately",
        "items": [
          "Cancellation opens a preview. The default choice stops searching and queued work while you keep files.",
          "Other choices can cancel in-progress transfers and delete verified incomplete files, or move exclusively owned completed files to Recycle Bin. Read the listed effects before confirming.",
          "Shared transfers and protected existing media can limit what cancellation removes. Do not assume Cancel always means either “delete everything” or “keep everything”."
        ]
      }
    ]
  },
  {
    "key": "downloads-workspace",
    "title": "Downloads workspace",
    "summary": "Downloads embeds the original qBittorrent WebUI. CP tracks the submissions it owns and handles Movie and TV completion through their separate import paths.",
    "details": [
      {
        "title": "Submit and monitor",
        "items": [
          "Use CP source review to submit approved magnets or torrent files to embedded qBittorrent.",
          "For Movie downloads, set the completed movie folder or leave it empty to use the first configured Movie library root. TV destinations follow the TV workflow.",
          "Inspect progress and transfer details in the original qBittorrent interface; its portable profile is separate from your ordinary system client."
        ]
      },
      {
        "title": "Completion and cancellation",
        "items": [
          "CP-managed Movie completion checks the payload before moving it into the library and removing the torrent entry without deleting the completed data.",
          "Removing an unfinished Movie torrent in qBittorrent is treated as cancellation, not as a successful import.",
          "TV publication verifies episode files and ownership separately. Use TV task cancellation for its reviewed file-removal choices."
        ]
      },
      {
        "title": "If a download is stuck",
        "items": [
          "Check the displayed transfer/import error, available disk space, destination access, and identity evidence. 100% alone does not prove import succeeded.",
          "Do not move or rename payload files underneath an active transfer.",
          "CP does not manage torrents in a separate system qBittorrent profile as though they were its own embedded submissions."
        ]
      }
    ]
  },
  {
    "key": "iptv-workspace",
    "title": "IPTV workspace",
    "summary": "IPTV supports multiple providers, each with its own saved catalog, favorites, lists, and history. Select the provider before browsing or syncing.",
    "details": [
      {
        "title": "Browse a provider",
        "items": [
          "Live TV and Series retain provider catalog organization. Provider View keeps separate movie sources; CP View groups accepted Film sources by verified movie identity.",
          "IPTV My Lists can organize provider items without adding them to CP Movie or TV Lists. Arabic and other Unicode text works without Ollama.",
          "Click a cast portrait to browse that person within the IPTV provider. The Filmography button opens the full Movie Discover filmography."
        ]
      },
      {
        "title": "Play and sync",
        "items": [
          "Sync refreshes the selected provider. Saved catalog membership is not a live test that a channel or movie stream works.",
          "Choose a movie version when several sources exist. IPTV playback uses CP’s local FFmpeg session; CP must stay running.",
          "Provider catalogs and movie metadata preparation have separate progress. Finished provider sync does not necessarily mean movie matching has finished."
        ]
      },
      {
        "title": "Keep ownership clear",
        "items": [
          "IPTV films and series do not become owned local Library files. Each provider’s iptv.sqlite and movie metadata remain separate.",
          "Switching providers must not be treated as switching to another copy of the same saved history or list.",
          "CP cannot supply an IPTV account, repair a dead channel, or guarantee provider artwork and titles are correct."
        ]
      }
    ]
  },
  {
    "key": "iptv-metadata",
    "title": "IPTV metadata and matching",
    "summary": "Use the selected provider’s metadata progress and Maintenance → IPTV → Review list to resolve listings after the first pass.",
    "details": [
      {
        "title": "Prepare and run the first pass",
        "items": [
          "IPTV movie metadata uses its own TMDB settings, shared across IPTV providers and separate from Movie/TV settings. Configure them in the IPTV settings area.",
          "Wait for provider sync and movie preparation, then use Start enrichment or Continue enrichment as available. Progress and failures are saved for that provider.",
          "First-pass matching checks provider and TMDB evidence. Accepted matches, unresolved listings, and technical failures are different outcomes."
        ]
      },
      {
        "title": "Start ChatGPT matching",
        "items": [
          "Review list shows each provider listing that needs a decision. Choose category, compare the suggested movies, or search for a match using the action on its card.",
          "To start a scan, select listings in Review list. Check the selected count, titles per request and request allowance, then choose Start matching.",
          "Verified film matches apply automatically in new bulk sessions. Unresolved titles remain for review; classification and ordinary matching previews still require explicit Apply.",
          "The selected set belongs to the saved session. Finish or cancel it before starting a different selection; changing visible filters does not silently replace its work."
        ]
      },
      {
        "title": "Pause, continue, and review",
        "items": [
          "Pause matching retains saved progress. Continue resumes eligible work; a request-budget pause can require an additional allowance.",
          "Scan results shows what happened during the saved scan. Open an outcome count to inspect those listings. Review list always shows the work remaining in the current catalog.",
          "Cancel matching stops future work; it does not undo matches already saved. Review reported failures before retrying.",
          "Manual choices and current source evidence are checked before writes. A plausible AI title alone is insufficient; Plays keep their classification, while Sports and Music are classification-only."
        ]
      }
    ]
  },
  {
    "key": "chatgpt",
    "title": "AI providers and ChatGPT",
    "summary": "Choose ChatGPT or Ollama in Settings → AI Provider & ChatGPT. The selected provider and each feature’s readiness determine which AI actions are available.",
    "details": [
      {
        "title": "Connect and choose a model",
        "items": [
          "Choose ChatGPT, then Continue with ChatGPT. Complete browser sign-in and consent, select the account, and Load available models.",
          "Choose an account model, Save ChatGPT settings, then Test ChatGPT connection. Inspect the per-feature Ready messages for missing dependencies.",
          "For Ollama, configure its URL and model. A local model runs through your Ollama service; a cloud model uses cloud access and is not an offline-only choice."
        ]
      },
      {
        "title": "Control shared evidence",
        "items": [
          "Movie Smart Match basename/title hints and IPTV playlist/title evidence have separate opt-ins. Enable only the evidence required for the feature you choose.",
          "Full local paths, IPTV stream addresses, and provider credentials stay on this PC in these evidence flows.",
          "Disconnect affects the chosen account. Another PC or data folder needs its own sign-in; transferable backups do not carry usable account credentials and host identity."
        ]
      },
      {
        "title": "Understand saved AI work",
        "items": [
          "A running request keeps its original provider, account, and model. Provider failures stay visible; change providers deliberately in Settings.",
          "Recommendations accept a positive whole-number target and retain verified batches. Follow-up keeps conversation context; New conversation starts fresh context.",
          "Smart Match and ordinary IPTV previews require review and Apply. The explicitly started IPTV bulk flow is the documented exception for automatically applying verified film matches."
        ]
      }
    ]
  },
  {
    "key": "ai-control-workspace",
    "title": "AI Control workspace",
    "summary": "AI Control turns plain-language requests into results and reviewable actions using CP’s Movie, TV, and IPTV workflows.",
    "details": [
      {
        "title": "Ask and inspect",
        "items": [
          "Enable AI Control Experimental and configure the selected AI provider. Review feature readiness and trusted indexers in Settings.",
          "Use concrete requests with the title, media type, scope, and desired action. Inspect validated results, selected targets, and the prepared plan.",
          "ChatGPT can prepare Movie, TV, and IPTV actions. Available Ollama behavior and optional curated lists follow that provider’s controls."
        ]
      },
      {
        "title": "Confirm actual actions",
        "items": [
          "Review and confirm each prepared action. Typing a command alone does not authorize downloads, list changes, or cleanup.",
          "Destructive actions can require an additional confirmation phrase. A changed or stale target may require a fresh review.",
          "Read completion receipts and failures; a requested action is not the same as a completed action."
        ]
      },
      {
        "title": "Scope and limitations",
        "items": [
          "Creative suggestions still need factual identity checks. AI does not replace TMDB verification or native source/import rules.",
          "Exhaustive studio-film requests default to released films at least 60 minutes long, including documentaries. Specify shorts, upcoming films, or a different documentary scope explicitly.",
          "Unknown runtime remains unresolved. Large requests may need explicit continuation; inspect saved progress instead of submitting the same command repeatedly."
        ]
      }
    ]
  },
  {
    "key": "local-playback",
    "title": "Local playback",
    "summary": "Cinema Paradiso Player and the operating-system player apply to local Library files. IPTV and web streaming use their own playback paths.",
    "details": [
      {
        "title": "Configure local playback",
        "items": [
          "In Settings → Local playback, choose the operating-system player or Cinema Paradiso Player. Check the runtime status and use Verify player.",
          "Set resume behavior, completion threshold, preferred tracks, subtitle options, audio, and keyboard preferences in the player settings.",
          "Online subtitle providers need their own configured access. Built-in or local subtitle tracks do not depend on an online subtitle account."
        ]
      },
      {
        "title": "Resume and versions",
        "items": [
          "Open the relevant Movie file or TV episode version. An unavailable file cannot be recovered by changing player preferences.",
          "Saved local progress supplies resume and Continue Watching. Completion follows the configured threshold rather than merely opening the player.",
          "For TV, keep the selected episode and available version in view when checking progress or playback problems."
        ]
      },
      {
        "title": "Troubleshooting",
        "items": [
          "If the native runtime is missing or fails verification, read its status and check the operating-system playback option.",
          "Closing an IPTV/web dialog is different from closing the native local player. Diagnose the player that actually opened.",
          "Do not assume web stream playback updates the same watch-progress record as a local Movie or TV file."
        ]
      }
    ]
  },
  {
    "key": "streaming",
    "title": "Streaming and trailers",
    "summary": "Movie Stream opens a source chooser. Web providers, saved IPTV sources, YouTube movie searches, and trailers have different availability rules.",
    "details": [
      {
        "title": "Choose a movie source",
        "items": [
          "Pick a saved IPTV provider match or an available web source, then choose a specific IPTV version if prompted. Change source returns to the chooser.",
          "Choose Just find it AI to search public watch pages with your connected ChatGPT account. Original audio appears first. Play in CP opens the video here, and Open website takes you to the watch page.",
          "Disabling web streaming does not disable IPTV. A Movie chooser can still offer saved IPTV sources; TV web episode links depend on the web streaming setting.",
          "“In catalog” refers to saved provider membership. “Catalog unavailable” means CP could not establish membership, not that the provider definitely lacks the movie."
        ]
      },
      {
        "title": "YouTube movies and trailers",
        "items": [
          "YouTube movie search needs the YouTube API setup and known movie runtime. Results within ±5% of runtime are possible matches for you to inspect, not verified full-film identities.",
          "Search more continues the search. Use GPT explicitly requests extra search help with the selected ChatGPT account; it does not run merely because you opened the chooser.",
          "Trailers use the in-app trailer modal. If a video blocks embedding, use Open on YouTube where offered or choose another result."
        ]
      },
      {
        "title": "Know the limits",
        "items": [
          "Web-source availability is unknown until tried. Provider failures, regional restrictions, and blocked embeds cannot be fixed by a poster or metadata match.",
          "Configure movie URL templates with {tmdb_id} or {imdb_id}; TV episode templates also use {season_number} and {episode_number}.",
          "Opening a TV web link does not mark its episode watched. Unreleased unowned movies retain their playback/source restrictions."
        ]
      }
    ]
  },
  {
    "key": "ratings",
    "title": "Ratings and availability badges",
    "summary": "Movie cards can show Rotten Tomatoes scores from Plex and IPTV availability from saved provider catalogs. Neither indicator grants local ownership.",
    "details": [
      {
        "title": "Read ratings",
        "items": [
          "Critics and audience scores are separate. A missing score is not a zero, and some Plex records do not provide both scores.",
          "Saved scores for accepted owned movies can remain available offline. Scores for unowned titles require available Plex.",
          "Ratings load independently of movie cards. Missing scores or an unavailable optional service should not block browsing."
        ]
      },
      {
        "title": "Read availability",
        "items": [
          "Owned means a matched local Library copy; IPTV badges indicate matches in a provider’s saved catalog.",
          "An IPTV match can open the source chooser without requiring a new online catalog search.",
          "No badge is not proof of live provider absence when the saved catalog or its metadata is unavailable."
        ]
      },
      {
        "title": "If indicators look incomplete",
        "items": [
          "Check the movie identity and the relevant Plex or IPTV setup. A wrong identity can attach the wrong expectations to a title.",
          "Sync and match IPTV catalogs through their existing controls when needed. A catalog match still does not guarantee the stream will play.",
          "Do not expect every discovered film to have ratings, IPTV matches, or a local copy."
        ]
      }
    ]
  },
  {
    "key": "settings-workspace",
    "title": "Settings workspace",
    "summary": "Settings holds library locations, app data, player preferences, TV enablement, integrations, IPTV providers, and AI policy.",
    "details": [
      {
        "title": "Save the right panel",
        "items": [
          "Save each panel’s edits before using tests that read saved values. TMDB and YouTube use Test key; Ollama uses Test Model; ChatGPT has its own connection test.",
          "IPTV Save & Test validates the selected provider; Sync refreshes its catalog. Movie/TV and IPTV metadata settings are separate.",
          "Ready confirms a particular setup check, not every later search, download, stream, or match."
        ]
      },
      {
        "title": "Set policy deliberately",
        "items": [
          "Keep Movie and TV roots and download destinations appropriate to their media. The Movie completed-folder fallback is the first Movie root.",
          "Choose trusted release, download, and AI Control indexers for their respective actions. One successful Prowlarr connection does not choose every policy for you.",
          "App Data controls where local lists, catalogs, caches, and saved work live. Changing folders is not a substitute for reconnecting protected ChatGPT credentials."
        ]
      },
      {
        "title": "Maintain integrations",
        "items": [
          "Update qBittorrent changes the embedded portable runtime when that action is available; it does not update a separate system installation.",
          "Use supported Settings controls instead of pasting secrets into Help or AI prompts.",
          "Check the actual service error and saved configuration before assuming the whole application is broken."
        ]
      }
    ]
  },
  {
    "key": "safety-rules",
    "title": "Troubleshooting and safety",
    "summary": "Start with the affected workspace’s status and exact error. Keep file deletion, metadata correction, source selection, and playback as distinct actions.",
    "details": [
      {
        "title": "Protect files and identities",
        "items": [
          "Review destructive previews and their actual paths. Do not infer permission to delete from an upgrade or duplicate recommendation.",
          "Movie, TV, and IPTV have separate ownership and review rules. Do not use a match in one catalog to bypass checks in another.",
          "CP restricts torrent-file retrieval to supported configured search results rather than arbitrary browser-submitted URLs."
        ]
      },
      {
        "title": "Read failures accurately",
        "items": [
          "An empty result is different from a failed service call. Check missing keys, provider readiness, stale selections, and retry messages.",
          "Saved AI or IPTV progress can be resumed when its controls allow it. Refreshing a page does not itself grant another request budget or undo completed changes.",
          "Check Notifications for recorded activity and open the affected workspace for its current state."
        ]
      },
      {
        "title": "Power and recovery",
        "items": [
          "Power → RESET reloads the frontend; RESTART restarts CP. These are different from stopping CP or shutting down the computer.",
          "Review the Power menu’s download-wait and qBittorrent options before closing anything. IPTV sessions need CP running.",
          "Keep incomplete downloads separate from finished media and use the workflow’s recovery controls instead of manually moving active payloads."
        ]
      }
    ]
  }
];

const helpSections = [
  {
    "key": "plex",
    "title": "Plex",
    "status": "Optional",
    "summary": "Connect Plex for metadata matching and optional Rotten Tomatoes ratings. Local browsing does not require Plex.",
    "links": [
      [
        "Download Plex Media Server",
        "https://www.plex.tv/media-server-downloads/"
      ],
      [
        "Find X-Plex-Token",
        "https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/"
      ]
    ],
    "steps": [
      "Install Plex Media Server and configure the libraries you want CP to read.",
      "Use the linked Plex instructions to obtain your X-Plex-Token; keep the token private.",
      "In CP, enter the Plex URL and token, choose Save Plex, then Test saved.",
      "Use Refresh Plex Cache when you need CP to refresh its saved Plex metadata. Force Plex Scan is a separate request to Plex.",
      "Plex connectivity does not guarantee a score exists for every film; saved owned-movie ratings and online unowned ratings have different availability rules."
    ],
    "settingsHash": "plex"
  },
  {
    "key": "prowlarr",
    "title": "Prowlarr",
    "status": "Required for torrent search",
    "summary": "Configure source search and the trusted indexers used by Movie releases, downloads, TV acquisition, and AI Control.",
    "links": [
      [
        "Download Prowlarr",
        "https://prowlarr.com/"
      ],
      [
        "Prowlarr Quick Start",
        "https://wiki.servarr.com/prowlarr/quick-start-guide"
      ]
    ],
    "steps": [
      "Install Prowlarr, add indexers in its WebUI, and test those indexers there.",
      "Copy its API key and enter its URL and key in CP. The usual local port is 9696.",
      "Choose Save Prowlarr, then Test saved.",
      "Choose Trusted indexers for release availability, and review the separate download and AI Control indexer choices for those workflows.",
      "A successful connection is not a guarantee that any particular movie or episode has a suitable release."
    ],
    "settingsHash": "prowlarr"
  },
  {
    "key": "tmdb",
    "title": "TMDB",
    "status": "Recommended for metadata",
    "summary": "TMDB supplies Movie/TV identities, artwork, plots, people, discovery, and trailer metadata. IPTV has separate metadata settings.",
    "links": [
      [
        "TMDB API Getting Started",
        "https://developer.themoviedb.org/reference/intro/getting-started"
      ],
      [
        "TMDB Authentication",
        "https://developer.themoviedb.org/docs/authentication-application"
      ]
    ],
    "steps": [
      "Create or sign in to a TMDB account and follow the linked API setup instructions.",
      "Enter the v3 API key expected by CP, choose Save TMDB, then Test key.",
      "Use the adult metadata-search option only when you want matching to include adult titles.",
      "Configure IPTV’s own TMDB key in its metadata settings; saving this Movie/TV key does not configure IPTV automatically."
    ],
    "settingsHash": "tmdb"
  },
  {
    "key": "tv",
    "title": "Native TV library",
    "status": "Optional local library",
    "summary": "Enable series and episode workflows with TV roots separate from Movie roots and IPTV Series.",
    "links": [],
    "steps": [
      "Enable native TV under Native TV library.",
      "Enter existing TV library roots, one folder per line, then Save TV settings.",
      "Use Find new TV folders and review unresolved identities in Maintenance → TV Identity.",
      "After assigning the correct show, use Scan assigned TV files to link eligible episodes.",
      "For managed downloads, also configure Prowlarr, trusted download indexers, quality settings, and embedded qBittorrent."
    ],
    "settingsHash": "tv"
  },
  {
    "key": "streaming",
    "title": "Streaming Link",
    "status": "Optional web sources",
    "summary": "Choose a web provider or custom templates for movies and TV episodes. Saved IPTV movie sources remain a separate choice.",
    "links": [
      [
        "TMDB API Getting Started",
        "https://developer.themoviedb.org/reference/intro/getting-started"
      ]
    ],
    "steps": [
      "Turn on Enable Stream buttons for web streaming, choose a streaming provider or Custom URL, and set the button label if needed.",
      "Custom movie templates use {tmdb_id} or {imdb_id}. Use only http or https URLs; CP resolves IMDb identity when required.",
      "Custom TV templates use the TV ID and exact {season_number} and {episode_number}.",
      "Choose Save Streaming. For movies, open Stream and select a source; TV episode web links use the configured episode template.",
      "Disabling this web setting does not disable IPTV playback or saved IPTV movie source choices."
    ],
    "settingsHash": "streaming"
  },
  {
    "key": "youtube",
    "title": "YouTube Data API",
    "status": "Optional",
    "summary": "Use a saved YouTube key for expanded trailer feeds, missing-trailer search, and YouTube movie-source searches.",
    "links": [],
    "steps": [
      "Enter your YouTube Data API v3 key under YouTube Data API.",
      "Set the two-letter Trailer availability country, such as EG for Egypt, then Save YouTube and Test key.",
      "Without a key, Home can use public feeds, but API-dependent searches are unavailable.",
      "For full-movie candidates, open Movie Stream → YouTube. Inspect runtime-filtered results; matching duration alone does not verify the film.",
      "Use GPT is a separate explicit action that also needs a ready ChatGPT setup."
    ],
    "settingsHash": "youtube"
  },
  {
    "key": "iptv",
    "title": "IPTV Providers",
    "status": "Optional accounts; FFmpeg for playback",
    "summary": "Add your own Xtream accounts. Each provider keeps its catalog and user state separate.",
    "links": [
      [
        "FFmpeg Official Website",
        "https://ffmpeg.org/"
      ],
      [
        "FFmpeg Download Options",
        "https://ffmpeg.org/download.html"
      ]
    ],
    "steps": [
      "Open IPTV Providers and add a provider with its name, server URL, username, and password.",
      "Use Save & Test. A new provider authenticates before its first sync; use Sync for a later catalog refresh.",
      "Allow invalid provider TLS certificates only for a provider that requires this exception.",
      "Choose the provider in IPTV before browsing, syncing, or using Maintenance. Keep CP running during IPTV playback.",
      "Configure IPTV movie metadata separately, wait for movie preparation, and use its enrichment controls before reviewing Unmatched."
    ],
    "settingsHash": "iptv"
  },
  {
    "key": "chatgpt",
    "title": "AI Provider & ChatGPT",
    "status": "Optional AI provider",
    "summary": "Connect an account and choose its model for supported AI features; review feature-specific readiness and evidence permissions.",
    "links": [],
    "steps": [
      "Choose ChatGPT in AI Provider & ChatGPT, then Continue with ChatGPT.",
      "Complete sign-in and consent in your browser. Select the connected account and Load available models.",
      "Select a model and a positive whole-number recommendation target. Enable Movie or IPTV evidence opt-ins only as needed.",
      "Choose Save ChatGPT settings, then Test ChatGPT connection.",
      "Review each feature’s readiness. Disconnect or reconnect the intended account explicitly; a different device or data folder needs its own sign-in."
    ],
    "settingsHash": "chatgpt"
  },
  {
    "key": "ollama",
    "title": "Ollama",
    "status": "Optional AI provider",
    "summary": "Use a configured Ollama service and an available local or cloud model. Cloud models are not an offline-only option.",
    "links": [
      [
        "Download Ollama",
        "https://ollama.com/"
      ],
      [
        "Ollama Quickstart",
        "https://docs.ollama.com/quickstart"
      ],
      [
        "Ollama Model Library",
        "https://ollama.com/library"
      ]
    ],
    "steps": [
      "Install and run Ollama, and make a suitable local model or authorized cloud model available.",
      "In CP, set the Ollama service URL, usually http://localhost:11434, then select a model.",
      "For cloud choices, Scan Cloud Access checks models with small requests. Find an exact cloud model and Verify & use it when needed.",
      "Choose Save Ollama, then Test Model. Select Ollama under AI Provider & ChatGPT for the general AI provider.",
      "IPTV’s optional Ollama assistance has separate settings; ordinary Arabic/Unicode IPTV browsing does not require it."
    ],
    "settingsHash": "ollama"
  },
  {
    "key": "ai-control",
    "title": "AI Control",
    "status": "Experimental",
    "summary": "Enable reviewable natural-language actions through the AI provider and CP workflows you have configured.",
    "links": [
      [
        "Ollama Model Library",
        "https://ollama.com/library"
      ]
    ],
    "steps": [
      "Configure the selected provider under AI Provider & ChatGPT; complete that provider’s setup and readiness checks.",
      "Enable AI Control Experimental. If using Ollama-curated lists, review that option as well.",
      "Choose AI Control trusted indexers for download planning, then Save AI Control.",
      "Open AI Control, enter a concrete request, inspect the prepared results and actions, and confirm only the intended targets.",
      "Read the resulting receipt or error. A preview is not execution, and an instruction to download is not proof of a completed import."
    ],
    "settingsHash": "ai-control"
  },
  {
    "key": "qbittorrent",
    "title": "qBittorrent",
    "status": "Embedded portable runtime or system client",
    "summary": "Choose how CP submits torrents. Managed completion uses the embedded runtime and keeps Movie and TV import rules separate.",
    "links": [
      [
        "qBittorrent Official Website",
        "https://www.qbittorrent.org/"
      ],
      [
        "qBittorrent Downloads",
        "https://www.qbittorrent.org/download"
      ]
    ],
    "steps": [
      "Choose embedded qBittorrent or the system default client, then Save qBittorrent.",
      "Set the completed Movie folder or leave it empty to use the first Movie library root. Configure TV roots through Native TV library.",
      "Keep incomplete payloads outside finished library folders.",
      "Use Update qBittorrent when available to update the embedded portable runtime; it does not update your separate system client.",
      "Open Downloads to use the original qBittorrent WebUI. Inspect CP import errors before assuming a 100% transfer is ready in Library."
    ],
    "settingsHash": "qbittorrent"
  }
];

export default function HelpWorkspace() {
  return (
    <section className="help-workspace" aria-label="Cinema Paradiso Help">
      <div className="help-intro">
        <p className="eyebrow">APP MANUAL & SETUP GUIDE</p>
        <h2>Help</h2>
        <p>
          Use this page as the Cinema Paradiso Manual first, then as the setup guide for optional services.
          Settings remains the place for Ready states, connection tests, and saved configuration.
        </p>
      </div>
      <div className="help-section-heading">
        <p className="eyebrow">APP MANUAL</p>
        <h3>Cinema Paradiso Manual</h3>
        <p>Each section below explains when to use the workspace, what CP controls, what it deliberately avoids, and the mistakes that usually create confusion.</p>
      </div>
      <div className="manual-section-stack">
        {manualSections.map((section) => (
          <article className="manual-card" key={section.key}>
            <header className="manual-card-header">
              <span className="manual-tag">{section.title}</span>
              <h3>{section.title}</h3>
              <p>{section.summary}</p>
            </header>
            <div className="manual-detail-grid">
              {section.details.map((detail) => (
                <div className="manual-detail" key={`${section.key}-${detail.title}`}>
                  <h4>{detail.title}</h4>
                  <ul>
                    {detail.items.map((item) => <li key={item}>{item}</li>)}
                  </ul>
                </div>
              ))}
            </div>
          </article>
        ))}
      </div>
      <div className="help-section-heading">
        <p className="eyebrow">OPTIONAL INTEGRATIONS</p>
        <h3>Dependency setup</h3>
        <p>These integrations are optional pieces around Cinema Paradiso. Install only what matches the workflows you want to use.</p>
      </div>
      <div className="help-grid">
        {helpSections.map((section) => (
          <article className="help-card" key={section.key}>
            <header className="help-card-header">
              <div>
                <span className="help-status-pill">{section.status}</span>
                <h3>{section.title}</h3>
              </div>
              <ActionLink className="help-settings-link" href={`/settings#settings-${section.settingsHash}`}>Open Settings</ActionLink>
            </header>
            <p>{section.summary}</p>
            <ol className="help-step-list">
              {section.steps.map((step) => <li key={step}>{step}</li>)}
            </ol>
            <div className="help-link-row">
              {section.links.map(([label, url]) => (
                <a key={url} href={url} target="_blank" rel="noreferrer">
                  <ExternalLink size={14} /> {label}
                </a>
              ))}
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
