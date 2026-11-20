export function isUnreleasedMovie(movie) {
  const releaseDate = String(movie?.release_date || '').trim();
  if (!/^\d{4}-\d{2}-\d{2}$/.test(releaseDate)) return false;
  return releaseDate > localMovieDate();
}

function localMovieDate() {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${now.getFullYear()}-${month}-${day}`;
}

const RECENT_MOVIE_RELEASE_MS = 90 * 24 * 60 * 60 * 1000;

function movieCalendarDay(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value || '')) return null;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.valueOf()) && date.toISOString().slice(0, 10) === value ? date : null;
}

function monthAfterMovieDate(date) {
  const nextMonth = new Date(date);
  nextMonth.setUTCMonth(nextMonth.getUTCMonth() + 1, 1);
  const monthEnd = new Date(nextMonth);
  monthEnd.setUTCMonth(monthEnd.getUTCMonth() + 1, 0);
  nextMonth.setUTCDate(Math.min(date.getUTCDate(), monthEnd.getUTCDate()));
  return nextMonth;
}

export function movieReleaseFacts(releaseDate, schedule, today = localMovieDate()) {
  const facts = { cinema: false, digitalDate: '', digitalState: '', sameDay: false };
  const primary = movieCalendarDay(releaseDate) || movieCalendarDay(schedule?.primary_release_date);
  const current = movieCalendarDay(today);
  if (!primary || !current || !schedule) return facts;

  const cinemaDates = schedule.cinema_dates || [];
  const firstCinema = movieCalendarDay(cinemaDates[0]);
  facts.cinema = cinemaDates.includes(releaseDate);
  const original = firstCinema && firstCinema < primary ? firstCinema : primary;
  const recent = current - original <= RECENT_MOVIE_RELEASE_MS;
  const digital = movieCalendarDay(schedule.first_digital_date);

  if (!digital) {
    if (recent && firstCinema && firstCinema <= current && schedule.first_digital_date === '') {
      facts.digitalState = 'pending';
    }
    return facts;
  }

  if (digital > current && recent) {
    facts.digitalState = 'upcoming';
  } else if (digital <= current && current < monthAfterMovieDate(digital)
    && (recent || digital - original <= RECENT_MOVIE_RELEASE_MS)) {
    facts.digitalState = 'released';
  }

  if (facts.digitalState) {
    facts.digitalDate = schedule.first_digital_date;
    facts.sameDay = facts.digitalState === 'upcoming' && facts.digitalDate === releaseDate;
  }
  return facts;
}

const RELEASE_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export function formatReleaseDateLabel(value) {
  const releaseDate = String(value || '').trim();
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(releaseDate);
  if (!match) return '';
  const [, year, month, day] = match;
  const monthIndex = Number(month) - 1;
  const dayNumber = Number(day);
  if (monthIndex < 0 || monthIndex > 11 || dayNumber < 1 || dayNumber > 31) return '';
  return `${RELEASE_MONTHS[monthIndex]} ${dayNumber}, ${year}`;
}

export function formatVoteCount(value, { includeLabel = true } = {}) {
  const votes = Number(value || 0);
  if (!votes) return '';
  const label = includeLabel ? ' votes' : '';
  if (votes >= 1000000) return `${(votes / 1000000).toFixed(votes >= 10000000 ? 0 : 1)}M${label}`;
  if (votes >= 1000) return `${(votes / 1000).toFixed(votes >= 10000 ? 0 : 1)}K${label}`;
  return `${votes}${label}`;
}
