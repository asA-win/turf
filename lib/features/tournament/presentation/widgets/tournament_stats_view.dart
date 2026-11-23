import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/theme/app_theme.dart';
import 'package:turf_app/features/tournament/data/tournament_repository.dart';
import 'package:turf_app/features/tournament/data/tournament_stats_calculator.dart';

class TournamentStatsView extends ConsumerStatefulWidget {
  final Map<String, dynamic> tournament;
  final bool isCreator;

  const TournamentStatsView({
    super.key,
    required this.tournament,
    this.isCreator = false,
  });

  @override
  ConsumerState<TournamentStatsView> createState() => _TournamentStatsViewState();
}

class _TournamentStatsViewState extends ConsumerState<TournamentStatsView> {
  String _selectedLeaderboardCategory = 'auto'; // 'topScorers', 'mvpAwards', 'cleanSheets', 'mostWins', 'mostAppearances'
  bool _isLoadingBackendStats = false;
  Map<String, dynamic>? _backendStats;

  @override
  void initState() {
    super.initState();
    _fetchBackendStatsSilently();
  }

  Future<void> _fetchBackendStatsSilently() async {
    final tournId = widget.tournament['backendId'] ?? widget.tournament['id'];
    if (tournId == null) return;

    if (mounted) {
      setState(() {
        _isLoadingBackendStats = true;
      });
    }
    try {
      final dio = ref.read(dioClientProvider);
      final stats = await TournamentRepository.instance.fetchTournamentStats(dio, tournId);
      if (stats != null && mounted) {
        setState(() {
          _backendStats = stats;
        });
      }
    } catch (_) {
      // Local dynamic calculator will serve as flawless source of truth
    } finally {
      if (mounted) {
        setState(() {
          _isLoadingBackendStats = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    // Dynamically calculate from live repository state, with backend stats as supplemental source
    final liveStats = _backendStats ?? TournamentStatsCalculator.calculate(widget.tournament);
    final bool hasCompletedMatches = liveStats['hasCompletedMatches'] == true;

    final general = liveStats['general'] as Map<String, dynamic>? ?? {};
    final highlights = liveStats['highlights'] as Map<String, dynamic>? ?? {};
    final teamRankings = (liveStats['teamRankings'] as List? ?? [])
        .map((e) => Map<String, dynamic>.from(e as Map))
        .toList();
    final teamSuperlatives = liveStats['teamSuperlatives'] as Map<String, dynamic>? ?? {};
    final playerLeaderboards = liveStats['playerLeaderboards'] as Map<String, dynamic>? ?? {};
    final records = (liveStats['records'] as List? ?? [])
        .map((e) => Map<String, dynamic>.from(e as Map))
        .toList();

    final sport = liveStats['sport'] as String? ?? 'Football';
    final scoreUnit = liveStats['scoreUnit'] as String? ?? 'Goals';
    final status = widget.tournament['status'] as String? ?? 'Open Entry';
    final bool isCompletedTournament = status == 'Completed';

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        // 1. Header Banner & Tournament Progress
        _buildProgressHeader(general, sport, status, isCompletedTournament),
        const SizedBox(height: 16),

        // 2. General Tournament Summary Cards
        _buildGeneralStatsGrid(general, scoreUnit),
        const SizedBox(height: 20),

        // Empty state notice if no matches have concluded yet
        if (!hasCompletedMatches) ...[
          _buildEmptyStatsCard(sport, scoreUnit),
        ] else ...[
          // 3. Match Highlights (Nail-biters & Dominant Blowouts)
          if (_hasHighlights(highlights)) ...[
            _buildSectionTitle('Match Highlights', Icons.stars_rounded, 'Key standout results'),
            const SizedBox(height: 12),
            _buildHighlightsSection(highlights, scoreUnit),
            const SizedBox(height: 22),
          ],

          // 4. Player Performance & Leaderboards (Podium UI)
          if (playerLeaderboards.isNotEmpty) ...[
            _buildPlayerLeaderboardSection(playerLeaderboards, sport, scoreUnit),
            const SizedBox(height: 22),
          ],

          // 5. Team Performance & Standings
          if (teamRankings.isNotEmpty) ...[
            _buildTeamPerformanceSection(teamRankings, teamSuperlatives, scoreUnit),
            const SizedBox(height: 22),
          ],

          // 6. Tournament Records & Milestones
          if (records.isNotEmpty) ...[
            _buildSectionTitle('Tournament Records', Icons.emoji_events_rounded, 'Historic achievements'),
            const SizedBox(height: 12),
            _buildRecordsGrid(records),
            const SizedBox(height: 14),
          ],
        ],
      ],
    );
  }

  bool _hasHighlights(Map<String, dynamic> highlights) {
    return highlights['highestScoringMatch'] != null ||
        highlights['closestMatch'] != null ||
        highlights['mostDominantVictory'] != null;
  }

  // ==========================================
  // 1. PROGRESS HEADER STRIP
  // ==========================================
  Widget _buildProgressHeader(
    Map<String, dynamic> general,
    String sport,
    String status,
    bool isCompleted,
  ) {
    final matchesPlayed = (general['matchesPlayed'] as num?)?.toInt() ?? 0;
    final totalScheduled = (general['totalMatchesScheduled'] as num?)?.toInt() ?? 0;
    final double progress = totalScheduled > 0 ? (matchesPlayed / totalScheduled).clamp(0.0, 1.0) : 0.0;
    final percentInt = (progress * 100).toInt();

    Color statusColor = AppTheme.primaryGreen;
    String statusLabel = 'Ongoing Tournament';
    if (isCompleted) {
      statusColor = const Color(0xFF2979FF);
      statusLabel = 'Tournament Concluded';
    } else if (matchesPlayed == 0) {
      statusColor = const Color(0xFFFFB300);
      statusLabel = 'Pending Match Kickoffs';
    }

    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: AppTheme.cardDark,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: AppTheme.cardBorder),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: 0.3),
            blurRadius: 10,
            offset: const Offset(0, 3),
          ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Row(
                children: [
                  Container(
                    padding: const EdgeInsets.all(7),
                    decoration: BoxDecoration(
                      color: _getSportAccentColor(sport).withValues(alpha: 0.18),
                      borderRadius: BorderRadius.circular(10),
                      border: Border.all(color: _getSportAccentColor(sport).withValues(alpha: 0.4)),
                    ),
                    child: Icon(_getSportIcon(sport), size: 16, color: _getSportAccentColor(sport)),
                  ),
                  const SizedBox(width: 9),
                  Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '$sport Analytics',
                        style: GoogleFonts.poppins(
                          color: Colors.white,
                          fontWeight: FontWeight.bold,
                          fontSize: 13.5,
                        ),
                      ),
                      Text(
                        statusLabel,
                        style: GoogleFonts.poppins(
                          color: statusColor,
                          fontSize: 10.5,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ],
                  ),
                ],
              ),
              Row(
                children: [
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                    decoration: BoxDecoration(
                      color: statusColor.withValues(alpha: 0.15),
                      borderRadius: BorderRadius.circular(20),
                      border: Border.all(color: statusColor.withValues(alpha: 0.4)),
                    ),
                    child: Text(
                      '$percentInt% Concluded',
                      style: GoogleFonts.poppins(
                        fontSize: 10.5,
                        fontWeight: FontWeight.bold,
                        color: statusColor,
                      ),
                    ),
                  ),
                  if (_isLoadingBackendStats) ...[
                    const SizedBox(width: 6),
                    const SizedBox(
                      width: 12,
                      height: 12,
                      child: CircularProgressIndicator(
                        strokeWidth: 1.5,
                        valueColor: AlwaysStoppedAnimation<Color>(AppTheme.primaryGreen),
                      ),
                    ),
                  ],
                ],
              ),
            ],
          ),
          const SizedBox(height: 12),
          ClipRRect(
            borderRadius: BorderRadius.circular(6),
            child: LinearProgressIndicator(
              value: progress,
              minHeight: 6,
              backgroundColor: const Color(0xFF1B2C20),
              valueColor: AlwaysStoppedAnimation<Color>(statusColor),
            ),
          ),
          const SizedBox(height: 8),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                '$matchesPlayed of $totalScheduled Matches Played',
                style: GoogleFonts.poppins(fontSize: 10.5, color: AppTheme.textGrey),
              ),
              Text(
                '${general['matchesRemaining'] ?? 0} Remaining',
                style: GoogleFonts.poppins(fontSize: 10.5, color: AppTheme.primaryGreen, fontWeight: FontWeight.w600),
              ),
            ],
          ),
        ],
      ),
    );
  }

  // ==========================================
  // 2. GENERAL STATS COMPACT GRID
  // ==========================================
  Widget _buildGeneralStatsGrid(Map<String, dynamic> general, String scoreUnit) {
    final matchesPlayed = general['matchesPlayed'] ?? 0;
    final totalMatches = general['totalMatchesScheduled'] ?? 0;
    final totalScore = general['totalScore'] ?? 0;
    final avgScore = general['averageScorePerMatch'] ?? 0.0;
    final totalTeams = general['totalTeams'] ?? 0;
    final totalPlayers = general['totalPlayers'] ?? 0;

    return Column(
      children: [
        Row(
          children: [
            Expanded(
              child: _statMiniCard(
                'Matches Played',
                '$matchesPlayed / $totalMatches',
                'Completed fixtures',
                Icons.sports_rounded,
                AppTheme.primaryGreen,
              ),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: _statMiniCard(
                'Total $scoreUnit',
                '$totalScore',
                'Aggregated tournament score',
                Icons.sports_score_rounded,
                const Color(0xFF00E5FF),
              ),
            ),
          ],
        ),
        const SizedBox(height: 10),
        Row(
          children: [
            Expanded(
              child: _statMiniCard(
                'Avg $scoreUnit / Match',
                avgScore > 0 ? '$avgScore' : '0.0',
                'Scoring intensity',
                Icons.speed_rounded,
                const Color(0xFFFFB300),
              ),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: _statMiniCard(
                'Win Decisiveness',
                '${general['decisiveRate'] ?? 0.0}%',
                '${general['decisiveWins'] ?? 0} decisive victories',
                Icons.offline_bolt_rounded,
                const Color(0xFFFF5252),
              ),
            ),
          ],
        ),
        const SizedBox(height: 10),
        Row(
          children: [
            Expanded(
              child: _statMiniCard(
                'Teams Registered',
                '$totalTeams',
                'Approved tournament squads',
                Icons.groups_rounded,
                const Color(0xFFAB47BC),
              ),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: _statMiniCard(
                'Total Athletes',
                '$totalPlayers',
                'Roster squad participants',
                Icons.person_pin_rounded,
                const Color(0xFF26A69A),
              ),
            ),
          ],
        ),
      ],
    );
  }

  Widget _statMiniCard(
    String title,
    String value,
    String subtitle,
    IconData icon,
    Color accentColor,
  ) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 12),
      decoration: BoxDecoration(
        color: AppTheme.cardDark,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: accentColor.withValues(alpha: 0.22)),
        gradient: LinearGradient(
          colors: [
            accentColor.withValues(alpha: 0.08),
            AppTheme.cardDark,
          ],
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
        ),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: 0.25),
            blurRadius: 6,
            offset: const Offset(0, 2),
          ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Flexible(
                child: Text(
                  title.toUpperCase(),
                  style: GoogleFonts.poppins(
                    fontSize: 9.5,
                    color: AppTheme.textGrey,
                    fontWeight: FontWeight.w700,
                    letterSpacing: 0.3,
                  ),
                  overflow: TextOverflow.ellipsis,
                ),
              ),
              Container(
                padding: const EdgeInsets.all(5),
                decoration: BoxDecoration(
                  color: accentColor.withValues(alpha: 0.15),
                  shape: BoxShape.circle,
                  border: Border.all(color: accentColor.withValues(alpha: 0.3)),
                ),
                child: Icon(icon, size: 12, color: accentColor),
              ),
            ],
          ),
          const SizedBox(height: 6),
          Text(
            value,
            style: GoogleFonts.poppins(
              fontSize: 17,
              fontWeight: FontWeight.w800,
              color: Colors.white,
              letterSpacing: -0.2,
            ),
          ),
          const SizedBox(height: 2),
          Text(
            subtitle,
            style: GoogleFonts.poppins(
              fontSize: 9.5,
              color: const Color(0xFF7A8D80),
              fontWeight: FontWeight.w500,
            ),
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
          ),
        ],
      ),
    );
  }

  // ==========================================
  // EMPTY STATE HELPER
  // ==========================================
  Widget _buildEmptyStatsCard(String sport, String scoreUnit) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 28),
      decoration: BoxDecoration(
        color: AppTheme.cardDark,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: AppTheme.cardBorder),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Container(
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              color: AppTheme.primaryGreen.withValues(alpha: 0.1),
              shape: BoxShape.circle,
            ),
            child: const Icon(Icons.analytics_outlined, size: 36, color: AppTheme.primaryGreen),
          ),
          const SizedBox(height: 14),
          Text(
            'No Match Statistics Yet',
            style: GoogleFonts.poppins(
              fontSize: 15,
              fontWeight: FontWeight.bold,
              color: Colors.white,
            ),
          ),
          const SizedBox(height: 6),
          Text(
            'Comprehensive match highlights, top performer podiums, and team rankings will calculate dynamically here as $sport fixtures are played and results are entered.',
            textAlign: TextAlign.center,
            style: GoogleFonts.poppins(
              fontSize: 11.5,
              color: AppTheme.textGrey,
              height: 1.5,
            ),
          ),
          const SizedBox(height: 14),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
            decoration: BoxDecoration(
              color: const Color(0xFF142419),
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: AppTheme.primaryGreen.withValues(alpha: 0.3)),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                const Icon(Icons.bolt_rounded, size: 14, color: AppTheme.primaryGreen),
                const SizedBox(width: 6),
                Text(
                  'Real-Time Sports Engine Active',
                  style: GoogleFonts.poppins(
                    fontSize: 10.5,
                    fontWeight: FontWeight.w600,
                    color: AppTheme.primaryGreen,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  // ==========================================
  // 3. MATCH HIGHLIGHTS (BLOWOUTS & NAILBITERS)
  // ==========================================
  Widget _buildHighlightsSection(Map<String, dynamic> highlights, String scoreUnit) {
    final highest = highlights['highestScoringMatch'] as Map<String, dynamic>?;
    final closest = highlights['closestMatch'] as Map<String, dynamic>?;
    final dominant = highlights['mostDominantVictory'] as Map<String, dynamic>?;

    return Column(
      children: [
        if (highest != null)
          _highlightCard(
            badge: 'HIGHEST SCORING MATCH',
            badgeColor: const Color(0xFFFF9100),
            icon: Icons.local_fire_department_rounded,
            title: '${highest['t1']} vs ${highest['t2']}',
            score: highest['scoreDisplay'] ?? '',
            subText: highest['summary'] ?? '',
            stage: highest['stage'] as String? ?? 'Championship Fixture',
          ),
        if (closest != null) ...[
          const SizedBox(height: 10),
          _highlightCard(
            badge: 'CLOSEST FINISH',
            badgeColor: const Color(0xFF00E5FF),
            icon: Icons.bolt_rounded,
            title: '${closest['t1']} vs ${closest['t2']}',
            score: closest['scoreDisplay'] ?? '',
            subText: closest['summary'] ?? '',
            stage: closest['stage'] as String? ?? 'Championship Fixture',
          ),
        ],
        if (dominant != null) ...[
          const SizedBox(height: 10),
          _highlightCard(
            badge: 'MOST DOMINANT VICTORY',
            badgeColor: AppTheme.primaryGreen,
            icon: Icons.emoji_events_rounded,
            title: '${dominant['winner']} def. ${dominant['loser']}',
            score: dominant['scoreDisplay'] ?? '',
            subText: dominant['summary'] ?? '',
            stage: dominant['stage'] as String? ?? 'Championship Fixture',
          ),
        ],
      ],
    );
  }

  Widget _highlightCard({
    required String badge,
    required Color badgeColor,
    required IconData icon,
    required String title,
    required String score,
    required String subText,
    required String stage,
  }) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppTheme.cardDark,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: badgeColor.withValues(alpha: 0.3)),
        gradient: LinearGradient(
          colors: [
            badgeColor.withValues(alpha: 0.08),
            AppTheme.cardDark,
          ],
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(
                  color: badgeColor.withValues(alpha: 0.2),
                  borderRadius: BorderRadius.circular(6),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Icon(icon, size: 12, color: badgeColor),
                    const SizedBox(width: 4),
                    Text(
                      badge,
                      style: GoogleFonts.poppins(
                        fontSize: 9,
                        fontWeight: FontWeight.bold,
                        color: badgeColor,
                      ),
                    ),
                  ],
                ),
              ),
              Text(
                stage,
                style: GoogleFonts.poppins(fontSize: 10, color: AppTheme.textGrey),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Expanded(
                child: Text(
                  title,
                  style: GoogleFonts.poppins(
                    fontSize: 13,
                    fontWeight: FontWeight.bold,
                    color: Colors.white,
                  ),
                  overflow: TextOverflow.ellipsis,
                ),
              ),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                decoration: BoxDecoration(
                  color: const Color(0xFF132218),
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(color: badgeColor.withValues(alpha: 0.5)),
                ),
                child: Text(
                  score,
                  style: GoogleFonts.poppins(
                    fontSize: 13.5,
                    fontWeight: FontWeight.bold,
                    color: badgeColor,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 4),
          Text(
            subText,
            style: GoogleFonts.poppins(
              fontSize: 10.5,
              color: const Color(0xFF8E9E94),
              fontWeight: FontWeight.w500,
            ),
          ),
        ],
      ),
    );
  }

  // ==========================================
  // 4. PLAYER PERFORMANCE & PODIUM LEADERBOARDS
  // ==========================================
  Widget _buildPlayerLeaderboardSection(
    Map<String, dynamic> playerLeaderboards,
    String sport,
    String scoreUnit,
  ) {
    // Collect available category keys
    final List<String> availableKeys = playerLeaderboards.keys.where((k) {
      final list = playerLeaderboards[k] as List? ?? [];
      return list.isNotEmpty;
    }).toList();

    if (availableKeys.isEmpty) return const SizedBox.shrink();

    // Default or fallback key
    String currentKey = _selectedLeaderboardCategory;
    if (currentKey == 'auto' || !availableKeys.contains(currentKey)) {
      currentKey = availableKeys.first;
    }

    final currentPlayers = (playerLeaderboards[currentKey] as List? ?? [])
        .map((e) => Map<String, dynamic>.from(e as Map))
        .toList();

    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: AppTheme.cardDark,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: AppTheme.cardBorder),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              _buildSectionTitle('Player Leaderboards', Icons.military_tech_rounded, 'Individual achievements'),
            ],
          ),
          const SizedBox(height: 12),

          // Category Chips
          SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: Row(
              children: availableKeys.map((key) {
                final isSelected = currentKey == key;
                final label = _getLeaderboardCategoryLabel(key, sport, scoreUnit);
                final icon = _getLeaderboardCategoryIcon(key);
                return Padding(
                  padding: const EdgeInsets.only(right: 8),
                  child: ChoiceChip(
                    label: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Icon(
                          icon,
                          size: 13,
                          color: isSelected ? Colors.black : Colors.white70,
                        ),
                        const SizedBox(width: 5),
                        Text(
                          label,
                          style: GoogleFonts.poppins(
                            fontSize: 11,
                            fontWeight: isSelected ? FontWeight.bold : FontWeight.w500,
                            color: isSelected ? Colors.black : Colors.white70,
                          ),
                        ),
                      ],
                    ),
                    selected: isSelected,
                    selectedColor: AppTheme.primaryGreen,
                    backgroundColor: const Color(0xFF142419),
                    side: BorderSide(
                      color: isSelected ? AppTheme.primaryGreen : AppTheme.cardBorder,
                    ),
                    onSelected: (val) {
                      if (val) {
                        setState(() => _selectedLeaderboardCategory = key);
                      }
                    },
                  ),
                );
              }).toList(),
            ),
          ),
          const SizedBox(height: 16),

          // Podium for Top 3
          if (currentPlayers.isNotEmpty)
            _buildPodiumUI(currentPlayers.take(3).toList()),

          // Subsequent Ranks (4+)
          if (currentPlayers.length > 3) ...[
            const SizedBox(height: 14),
            const Divider(color: AppTheme.cardBorder, height: 1),
            const SizedBox(height: 10),
            ...currentPlayers.skip(3).map((p) => _buildPlayerRankTile(p)),
          ],
        ],
      ),
    );
  }

  Widget _buildPodiumUI(List<Map<String, dynamic>> top3) {
    final first = top3.isNotEmpty ? top3[0] : null;
    final second = top3.length > 1 ? top3[1] : null;
    final third = top3.length > 2 ? top3[2] : null;

    return Row(
      crossAxisAlignment: CrossAxisAlignment.end,
      mainAxisAlignment: MainAxisAlignment.center,
      children: [
        // 2nd Place (Silver)
        if (second != null)
          Expanded(child: _podiumCol(second, 2, const Color(0xFFCFD8DC), 115))
        else
          const Expanded(child: SizedBox()),

        const SizedBox(width: 8),

        // 1st Place (Gold)
        if (first != null)
          Expanded(child: _podiumCol(first, 1, const Color(0xFFFFD700), 140, isWinner: true))
        else
          const Expanded(child: SizedBox()),

        const SizedBox(width: 8),

        // 3rd Place (Bronze)
        if (third != null)
          Expanded(child: _podiumCol(third, 3, const Color(0xFFCD7F32), 98))
        else
          const Expanded(child: SizedBox()),
      ],
    );
  }

  Widget _podiumCol(
    Map<String, dynamic> player,
    int rank,
    Color medalColor,
    double height, {
    bool isWinner = false,
  }) {
    final name = player['playerName'] as String? ?? 'Player';
    final team = player['teamName'] as String? ?? 'Team';
    final statValue = player['statValue'] as String? ?? '';

    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        // Player Avatar with Crown/Rank Badge
        Stack(
          alignment: Alignment.center,
          children: [
            Container(
              padding: const EdgeInsets.all(2.5),
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                border: Border.all(color: medalColor, width: isWinner ? 2.5 : 1.5),
                boxShadow: isWinner
                    ? [
                        BoxShadow(
                          color: medalColor.withValues(alpha: 0.35),
                          blurRadius: 10,
                          offset: const Offset(0, 2),
                        ),
                      ]
                    : null,
              ),
              child: CircleAvatar(
                radius: isWinner ? 22 : 18,
                backgroundColor: const Color(0xFF182A1D),
                child: Text(
                  name.isNotEmpty ? name[0].toUpperCase() : 'P',
                  style: GoogleFonts.poppins(
                    fontWeight: FontWeight.bold,
                    color: Colors.white,
                    fontSize: isWinner ? 14 : 12,
                  ),
                ),
              ),
            ),
            Positioned(
              bottom: 0,
              right: 0,
              child: Container(
                padding: const EdgeInsets.all(3.5),
                decoration: BoxDecoration(
                  color: medalColor,
                  shape: BoxShape.circle,
                ),
                child: Text(
                  '$rank',
                  style: GoogleFonts.poppins(
                    fontSize: 8,
                    fontWeight: FontWeight.bold,
                    color: Colors.black,
                  ),
                ),
              ),
            ),
          ],
        ),
        const SizedBox(height: 6),

        // Player Name
        Text(
          name,
          style: GoogleFonts.poppins(
            fontSize: isWinner ? 11.5 : 10.5,
            fontWeight: FontWeight.bold,
            color: Colors.white,
          ),
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
          textAlign: TextAlign.center,
        ),

        // Team Name
        Text(
          team,
          style: GoogleFonts.poppins(
            fontSize: 9.5,
            color: AppTheme.textGrey,
          ),
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
          textAlign: TextAlign.center,
        ),
        const SizedBox(height: 4),

        // Podium Block
        Container(
          height: height,
          width: double.infinity,
          decoration: BoxDecoration(
            gradient: LinearGradient(
              colors: [
                medalColor.withValues(alpha: isWinner ? 0.25 : 0.15),
                AppTheme.surfaceDark,
              ],
              begin: Alignment.topCenter,
              end: Alignment.bottomCenter,
            ),
            borderRadius: const BorderRadius.vertical(top: Radius.circular(12)),
            border: Border.all(color: medalColor.withValues(alpha: 0.5)),
          ),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Icon(
                isWinner ? Icons.workspace_premium_rounded : Icons.military_tech_rounded,
                color: medalColor,
                size: isWinner ? 20 : 16,
              ),
              const SizedBox(height: 4),
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 4),
                child: Text(
                  statValue,
                  style: GoogleFonts.poppins(
                    fontSize: isWinner ? 11 : 9.5,
                    fontWeight: FontWeight.bold,
                    color: medalColor,
                  ),
                  textAlign: TextAlign.center,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _buildPlayerRankTile(Map<String, dynamic> player) {
    final rank = player['rank'] ?? 4;
    final name = player['playerName'] as String? ?? 'Player';
    final team = player['teamName'] as String? ?? 'Team';
    final statValue = player['statValue'] as String? ?? '';
    final role = player['role'] as String?;

    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      decoration: BoxDecoration(
        color: const Color(0xFF122016),
        borderRadius: BorderRadius.circular(10),
      ),
      child: Row(
        children: [
          Container(
            width: 22,
            alignment: Alignment.center,
            child: Text(
              '#$rank',
              style: GoogleFonts.poppins(
                fontSize: 11,
                fontWeight: FontWeight.bold,
                color: AppTheme.textGrey,
              ),
            ),
          ),
          const SizedBox(width: 8),
          CircleAvatar(
            radius: 14,
            backgroundColor: const Color(0xFF233628),
            child: Text(
              name.isNotEmpty ? name[0].toUpperCase() : 'P',
              style: GoogleFonts.poppins(fontSize: 10, fontWeight: FontWeight.bold, color: Colors.white),
            ),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  name,
                  style: GoogleFonts.poppins(fontSize: 12, fontWeight: FontWeight.bold, color: Colors.white),
                  overflow: TextOverflow.ellipsis,
                ),
                Text(
                  role != null ? '$team • $role' : team,
                  style: GoogleFonts.poppins(fontSize: 10, color: AppTheme.textGrey),
                  overflow: TextOverflow.ellipsis,
                ),
              ],
            ),
          ),
          Text(
            statValue,
            style: GoogleFonts.poppins(
              fontSize: 11.5,
              fontWeight: FontWeight.bold,
              color: AppTheme.primaryGreen,
            ),
          ),
        ],
      ),
    );
  }

  // ==========================================
  // 5. TEAM PERFORMANCE & STANDINGS
  // ==========================================
  Widget _buildTeamPerformanceSection(
    List<Map<String, dynamic>> teamRankings,
    Map<String, dynamic> superlatives,
    String scoreUnit,
  ) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: AppTheme.cardDark,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: AppTheme.cardBorder),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          _buildSectionTitle('Team Rankings', Icons.leaderboard_rounded, 'Performance comparison'),
          const SizedBox(height: 12),

          // Superlative Spotlight Strip
          if (superlatives.isNotEmpty) ...[
            _buildTeamSuperlativesStrip(superlatives),
            const SizedBox(height: 16),
          ],

          // Table Header
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
            decoration: BoxDecoration(
              color: const Color(0xFF142419),
              borderRadius: BorderRadius.circular(8),
            ),
            child: Row(
              children: [
                const SizedBox(width: 22, child: Text('#', style: TextStyle(color: AppTheme.textGrey, fontSize: 10.5, fontWeight: FontWeight.bold))),
                const Expanded(flex: 3, child: Text('TEAM', style: TextStyle(color: AppTheme.textGrey, fontSize: 10.5, fontWeight: FontWeight.bold))),
                const Expanded(child: Center(child: Text('P', style: TextStyle(color: AppTheme.textGrey, fontSize: 10.5, fontWeight: FontWeight.bold)))),
                const Expanded(child: Center(child: Text('W', style: TextStyle(color: AppTheme.textGrey, fontSize: 10.5, fontWeight: FontWeight.bold)))),
                const Expanded(child: Center(child: Text('L', style: TextStyle(color: AppTheme.textGrey, fontSize: 10.5, fontWeight: FontWeight.bold)))),
                const Expanded(child: Center(child: Text('GD', style: TextStyle(color: AppTheme.textGrey, fontSize: 10.5, fontWeight: FontWeight.bold)))),
                const Expanded(child: Center(child: Text('PTS', style: TextStyle(color: AppTheme.primaryGreen, fontSize: 10.5, fontWeight: FontWeight.bold)))),
              ],
            ),
          ),
          const SizedBox(height: 6),

          // Team Rows
          ...teamRankings.asMap().entries.map((entry) {
            final rank = entry.key + 1;
            final t = entry.value;
            return _buildTeamTableRow(rank, t);
          }),
        ],
      ),
    );
  }

  Widget _buildTeamSuperlativesStrip(Map<String, dynamic> superlatives) {
    final bestAtk = superlatives['bestAttack'] as Map<String, dynamic>?;
    final bestDef = superlatives['bestDefense'] as Map<String, dynamic>?;
    final longestStreak = superlatives['longestStreak'] as Map<String, dynamic>?;

    return SingleChildScrollView(
      scrollDirection: Axis.horizontal,
      child: Row(
        children: [
          if (bestAtk != null)
            _superlativeChip(
              'BEST ATTACK',
              bestAtk['teamName'] as String? ?? '',
              bestAtk['value'] as String? ?? '',
              Icons.bolt_rounded,
              const Color(0xFFFFB300),
            ),
          if (bestDef != null) ...[
            const SizedBox(width: 8),
            _superlativeChip(
              'BEST DEFENSE',
              bestDef['teamName'] as String? ?? '',
              bestDef['value'] as String? ?? '',
              Icons.shield_rounded,
              const Color(0xFF00E5FF),
            ),
          ],
          if (longestStreak != null && (longestStreak['value'] as String? ?? '') != '0 Games') ...[
            const SizedBox(width: 8),
            _superlativeChip(
              'WIN STREAK',
              longestStreak['teamName'] as String? ?? '',
              longestStreak['value'] as String? ?? '',
              Icons.trending_up_rounded,
              AppTheme.primaryGreen,
            ),
          ],
        ],
      ),
    );
  }

  Widget _superlativeChip(
    String badge,
    String teamName,
    String stat,
    IconData icon,
    Color color,
  ) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
      decoration: BoxDecoration(
        color: const Color(0xFF142419),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: color.withValues(alpha: 0.3)),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, size: 14, color: color),
          const SizedBox(width: 6),
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                badge,
                style: GoogleFonts.poppins(fontSize: 8.5, fontWeight: FontWeight.bold, color: color),
              ),
              Text(
                '$teamName ($stat)',
                style: GoogleFonts.poppins(fontSize: 10.5, fontWeight: FontWeight.bold, color: Colors.white),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildTeamTableRow(int rank, Map<String, dynamic> team) {
    final name = team['teamName'] as String? ?? 'Team';
    final tag = team['teamTag'] as String? ?? '';
    final p = team['matchesPlayed'] ?? 0;
    final w = team['wins'] ?? 0;
    final l = team['losses'] ?? 0;
    final gd = (team['goalDifference'] as num?)?.toInt() ?? 0;
    final pts = team['points'] ?? 0;
    final isTop = rank == 1;

    return Container(
      margin: const EdgeInsets.only(bottom: 6),
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 9),
      decoration: BoxDecoration(
        color: isTop ? AppTheme.primaryGreen.withValues(alpha: 0.08) : const Color(0xFF122016),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(
          color: isTop ? AppTheme.primaryGreen.withValues(alpha: 0.35) : Colors.transparent,
        ),
      ),
      child: Row(
        children: [
          SizedBox(
            width: 22,
            child: Text(
              '$rank',
              style: GoogleFonts.poppins(
                fontSize: 11,
                fontWeight: FontWeight.bold,
                color: isTop ? AppTheme.primaryGreen : AppTheme.textGrey,
              ),
            ),
          ),
          Expanded(
            flex: 3,
            child: Row(
              children: [
                Container(
                  width: 8,
                  height: 8,
                  margin: const EdgeInsets.only(right: 6),
                  decoration: BoxDecoration(
                    color: _getColorFromJersey(team['jerseyColor'] as String?),
                    shape: BoxShape.circle,
                  ),
                ),
                Expanded(
                  child: Text(
                    tag.isNotEmpty ? '$name ($tag)' : name,
                    style: GoogleFonts.poppins(
                      fontSize: 11.5,
                      fontWeight: FontWeight.w600,
                      color: isTop ? AppTheme.primaryGreen : Colors.white,
                    ),
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
              ],
            ),
          ),
          Expanded(child: Center(child: Text('$p', style: GoogleFonts.poppins(fontSize: 11, color: Colors.white70)))),
          Expanded(child: Center(child: Text('$w', style: GoogleFonts.poppins(fontSize: 11, color: AppTheme.primaryGreen, fontWeight: FontWeight.w600)))),
          Expanded(child: Center(child: Text('$l', style: GoogleFonts.poppins(fontSize: 11, color: Colors.white54)))),
          Expanded(child: Center(child: Text('${gd > 0 ? "+" : ""}$gd', style: GoogleFonts.poppins(fontSize: 10.5, color: gd >= 0 ? Colors.white70 : Colors.redAccent)))),
          Expanded(child: Center(child: Text('$pts', style: GoogleFonts.poppins(fontSize: 12, fontWeight: FontWeight.bold, color: isTop ? AppTheme.primaryGreen : Colors.white)))),
        ],
      ),
    );
  }

  // ==========================================
  // 6. TOURNAMENT RECORDS GRID
  // ==========================================
  Widget _buildRecordsGrid(List<Map<String, dynamic>> records) {
    return Column(
      children: records.map((rec) {
        final title = rec['title'] as String? ?? 'Record';
        final record = rec['record'] as String? ?? '';
        final holder = rec['holder'] as String? ?? '';
        final stage = rec['stage'] as String? ?? '';
        return Container(
          margin: const EdgeInsets.only(bottom: 8),
          padding: const EdgeInsets.all(12),
          decoration: BoxDecoration(
            color: AppTheme.cardDark,
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: const Color(0xFFFFD700).withValues(alpha: 0.2)),
            gradient: LinearGradient(
              colors: [
                const Color(0xFFFFD700).withValues(alpha: 0.06),
                AppTheme.cardDark,
              ],
              begin: Alignment.topLeft,
              end: Alignment.bottomRight,
            ),
          ),
          child: Row(
            children: [
              Container(
                padding: const EdgeInsets.all(8),
                decoration: BoxDecoration(
                  color: const Color(0xFFFFD700).withValues(alpha: 0.15),
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(color: const Color(0xFFFFD700).withValues(alpha: 0.3)),
                ),
                child: const Icon(Icons.workspace_premium_rounded, size: 18, color: Color(0xFFFFD700)),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      title.toUpperCase(),
                      style: GoogleFonts.poppins(fontSize: 9, color: AppTheme.textGrey, fontWeight: FontWeight.w700, letterSpacing: 0.3),
                    ),
                    Text(
                      holder,
                      style: GoogleFonts.poppins(fontSize: 12, fontWeight: FontWeight.bold, color: Colors.white),
                      overflow: TextOverflow.ellipsis,
                    ),
                    if (stage.isNotEmpty)
                      Text(
                        stage,
                        style: GoogleFonts.poppins(fontSize: 9.5, color: const Color(0xFF6E8074)),
                        overflow: TextOverflow.ellipsis,
                      ),
                  ],
                ),
              ),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                decoration: BoxDecoration(
                  color: const Color(0xFFFFD700).withValues(alpha: 0.15),
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(color: const Color(0xFFFFD700).withValues(alpha: 0.35)),
                ),
                child: Text(
                  record,
                  style: GoogleFonts.poppins(
                    fontSize: 12,
                    fontWeight: FontWeight.bold,
                    color: const Color(0xFFFFD700),
                  ),
                ),
              ),
            ],
          ),
        );
      }).toList(),
    );
  }

  // ==========================================
  // HELPERS
  // ==========================================
  Widget _buildSectionTitle(String title, IconData icon, String subtitle) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Icon(icon, size: 15, color: AppTheme.primaryGreen),
            const SizedBox(width: 6),
            Text(
              title,
              style: GoogleFonts.poppins(
                fontSize: 13.5,
                fontWeight: FontWeight.bold,
                color: Colors.white,
              ),
            ),
          ],
        ),
        Text(
          subtitle,
          style: GoogleFonts.poppins(fontSize: 10, color: AppTheme.textGrey),
        ),
      ],
    );
  }

  String _getLeaderboardCategoryLabel(String key, String sport, String scoreUnit) {
    switch (key) {
      case 'topScorers':
        return 'Top $scoreUnit';
      case 'mvpAwards':
        return 'Match MVP / MOTM';
      case 'cleanSheets':
        return 'Clean Sheets';
      case 'mostWins':
        return 'Most Wins';
      case 'mostAppearances':
        return 'Appearances';
      case 'mostAssists':
        return 'Assists';
      default:
        return 'Leaderboard';
    }
  }

  IconData _getLeaderboardCategoryIcon(String key) {
    switch (key) {
      case 'topScorers':
        return Icons.sports_score_rounded;
      case 'mvpAwards':
        return Icons.stars_rounded;
      case 'cleanSheets':
        return Icons.shield_rounded;
      case 'mostWins':
        return Icons.emoji_events_rounded;
      case 'mostAppearances':
        return Icons.groups_rounded;
      case 'mostAssists':
        return Icons.handshake_rounded;
      default:
        return Icons.leaderboard_rounded;
    }
  }

  IconData _getSportIcon(String sport) {
    final s = sport.toLowerCase();
    if (s.contains('cricket')) return Icons.sports_cricket_rounded;
    if (s.contains('basketball')) return Icons.sports_basketball_rounded;
    if (s.contains('badminton')) return Icons.sports_tennis_rounded;
    if (s.contains('tennis')) return Icons.sports_baseball_rounded;
    if (s.contains('volleyball')) return Icons.sports_volleyball_rounded;
    return Icons.sports_soccer_rounded;
  }

  Color _getSportAccentColor(String sport) {
    final s = sport.toLowerCase();
    if (s.contains('cricket')) return const Color(0xFFFF9800);
    if (s.contains('basketball')) return const Color(0xFFF59E0B);
    if (s.contains('badminton')) return const Color(0xFF10B981);
    if (s.contains('tennis')) return const Color(0xFF8B5CF6);
    if (s.contains('volleyball')) return const Color(0xFFEC4899);
    return const Color(0xFF00E5FF);
  }

  Color _getColorFromJersey(String? colorName) {
    switch (colorName?.toLowerCase()) {
      case 'neon green':
        return const Color(0xFF00E676);
      case 'royal blue':
        return const Color(0xFF2979FF);
      case 'fire red':
        return const Color(0xFFFF5252);
      case 'sun yellow':
        return const Color(0xFFFFD600);
      case 'midnight black':
        return const Color(0xFF424242);
      case 'clean white':
        return const Color(0xFFECEFF1);
      case 'purple':
        return const Color(0xFFAB47BC);
      case 'orange':
        return const Color(0xFFFF9100);
      default:
        return AppTheme.primaryGreen;
    }
  }
}
