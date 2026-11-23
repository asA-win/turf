import 'dart:math';

/// Pure Dart service to dynamically calculate rich, accurate tournament statistics
/// from actual registered teams, rosters, and match fixture outcomes.
class TournamentStatsCalculator {
  /// Main calculator entry point
  static Map<String, dynamic> calculate(Map<String, dynamic> tournament) {
    final String sport = (tournament['sport'] as String? ?? 'Football').trim();
    final String sportLower = sport.toLowerCase();
    final String format = tournament['format'] as String? ?? 'Knockout';
    final String status = tournament['status'] as String? ?? 'Open Entry';

    // Sport-specific scoring terminology
    final String scoreUnit = _getScoreUnit(sportLower);
    final String scoreUnitSingular = _getScoreUnitSingular(sportLower);

    final rawTeams = (tournament['registeredTeams'] as List? ?? [])
        .map((e) => Map<String, dynamic>.from(e as Map))
        .toList();

    final approvedTeams = rawTeams
        .where((t) => (t['status'] as String? ?? 'Approved').toLowerCase() == 'approved')
        .toList();

    // Map team name -> roster of players
    final Map<String, List<Map<String, dynamic>>> teamRosters = {};
    int totalPlayers = 0;

    for (final t in approvedTeams) {
      final teamName = t['teamName'] as String? ?? 'Team';
      final rawPlayers = t['players'] as List? ?? [];
      final List<Map<String, dynamic>> playerList = [];

      for (final p in rawPlayers) {
        if (p is Map) {
          playerList.add(Map<String, dynamic>.from(p));
        }
      }

      if (playerList.isEmpty) {
        final captain = t['captainName'] as String? ?? 'Captain';
        playerList.add({
          'name': captain,
          'role': 'Captain',
          'jersey': '1',
        });
      }

      teamRosters[teamName] = playerList;
      totalPlayers += playerList.length;
    }

    final rawFixtures = (tournament['fixtures'] as List? ?? [])
        .map((f) => Map<String, dynamic>.from(f as Map))
        .toList();

    // Filter completed matches (status completed or winner declared)
    final completedMatches = rawFixtures.where((f) {
      final s = (f['status'] as String? ?? '').toLowerCase();
      final hasWinner = f['winnerName'] != null && (f['winnerName'] as String).isNotEmpty;
      return s == 'completed' || hasWinner;
    }).toList();

    final totalScheduled = rawFixtures.length;
    final matchesCompleted = completedMatches.length;
    final matchesRemaining = max(0, totalScheduled - matchesCompleted);

    int totalScore = 0;
    for (final m in completedMatches) {
      final s1 = (m['t1Score'] as num?)?.toInt() ?? 0;
      final s2 = (m['t2Score'] as num?)?.toInt() ?? 0;
      totalScore += (s1 + s2);
    }

    final double avgScore = matchesCompleted > 0
        ? double.parse((totalScore / matchesCompleted).toStringAsFixed(1))
        : 0.0;

    // Win distribution
    int decisiveWins = 0;
    int drawsOrPenalties = 0;
    for (final m in completedMatches) {
      final s1 = (m['t1Score'] as num?)?.toInt() ?? 0;
      final s2 = (m['t2Score'] as num?)?.toInt() ?? 0;
      final winner = m['winnerName'] as String?;
      if (s1 == s2 && (winner == null || winner.contains('Penalties') || winner.contains('Tie'))) {
        drawsOrPenalties++;
      } else {
        decisiveWins++;
      }
    }

    final double decisiveRate = matchesCompleted > 0
        ? double.parse(((decisiveWins / matchesCompleted) * 100).toStringAsFixed(1))
        : 0.0;

    // -------------------------------------------------------------
    // General Stats
    // -------------------------------------------------------------
    final generalStats = {
      'totalMatchesScheduled': totalScheduled,
      'matchesPlayed': matchesCompleted,
      'matchesCompleted': matchesCompleted,
      'matchesRemaining': matchesRemaining,
      'totalTeams': approvedTeams.isNotEmpty ? approvedTeams.length : ((tournament['totalSpots'] as num?)?.toInt() ?? 0),
      'totalPlayers': totalPlayers,
      'totalScore': totalScore,
      'averageScorePerMatch': avgScore,
      'scoreUnit': scoreUnit,
      'scoreUnitSingular': scoreUnitSingular,
      'decisiveWins': decisiveWins,
      'drawsOrPenalties': drawsOrPenalties,
      'decisiveRate': decisiveRate,
      'status': status,
    };

    // -------------------------------------------------------------
    // Match Highlights
    // -------------------------------------------------------------
    Map<String, dynamic>? highestScoringMatch;
    Map<String, dynamic>? closestMatch;
    Map<String, dynamic>? mostDominantVictory;

    if (completedMatches.isNotEmpty) {
      // 1. Highest scoring match
      Map<String, dynamic> topMatch = completedMatches.first;
      int maxScore = -1;
      for (final m in completedMatches) {
        final s1 = (m['t1Score'] as num?)?.toInt() ?? 0;
        final s2 = (m['t2Score'] as num?)?.toInt() ?? 0;
        if ((s1 + s2) > maxScore) {
          maxScore = s1 + s2;
          topMatch = m;
        }
      }

      final topT1 = topMatch['t1'] as String? ?? 'Team 1';
      final topT2 = topMatch['t2'] as String? ?? 'Team 2';
      final topS1 = (topMatch['t1Score'] as num?)?.toInt() ?? 0;
      final topS2 = (topMatch['t2Score'] as num?)?.toInt() ?? 0;
      highestScoringMatch = {
        'matchId': topMatch['id'] ?? topMatch['backendId'],
        'stage': topMatch['stage'] as String? ?? 'Match',
        't1': topT1,
        't2': topT2,
        't1Score': topS1,
        't2Score': topS2,
        'totalScore': maxScore,
        'scoreDisplay': '$topS1 - $topS2',
        'summary': '$maxScore $scoreUnit Aggregate',
        'description': 'Most explosive clash in the tournament featuring $maxScore total $scoreUnit.',
      };

      // 2. Closest match
      Map<String, dynamic> closeMatch = completedMatches.first;
      int minMargin = 999999;
      for (final m in completedMatches) {
        final s1 = (m['t1Score'] as num?)?.toInt() ?? 0;
        final s2 = (m['t2Score'] as num?)?.toInt() ?? 0;
        final margin = (s1 - s2).abs();
        if (margin < minMargin) {
          minMargin = margin;
          closeMatch = m;
        }
      }

      final cT1 = closeMatch['t1'] as String? ?? 'Team 1';
      final cT2 = closeMatch['t2'] as String? ?? 'Team 2';
      final cS1 = (closeMatch['t1Score'] as num?)?.toInt() ?? 0;
      final cS2 = (closeMatch['t2Score'] as num?)?.toInt() ?? 0;
      closestMatch = {
        'matchId': closeMatch['id'] ?? closeMatch['backendId'],
        'stage': closeMatch['stage'] as String? ?? 'Match',
        't1': cT1,
        't2': cT2,
        't1Score': cS1,
        't2Score': cS2,
        'margin': minMargin,
        'scoreDisplay': '$cS1 - $cS2',
        'summary': minMargin == 0 ? 'Tied / Decided by Shootout' : 'Margin: $minMargin $scoreUnitSingular',
        'description': minMargin == 0
            ? 'Absolute nail-biter decided by post-match tie-breaker shootout.'
            : 'Closest match in the tournament with only a $minMargin $scoreUnitSingular margin.',
      };

      // 3. Most dominant victory
      Map<String, dynamic> domMatch = completedMatches.first;
      int maxMargin = -1;
      for (final m in completedMatches) {
        final s1 = (m['t1Score'] as num?)?.toInt() ?? 0;
        final s2 = (m['t2Score'] as num?)?.toInt() ?? 0;
        final margin = (s1 - s2).abs();
        if (margin > maxMargin) {
          maxMargin = margin;
          domMatch = m;
        }
      }

      final dT1 = domMatch['t1'] as String? ?? 'Team 1';
      final dT2 = domMatch['t2'] as String? ?? 'Team 2';
      final dS1 = (domMatch['t1Score'] as num?)?.toInt() ?? 0;
      final dS2 = (domMatch['t2Score'] as num?)?.toInt() ?? 0;
      final winner = (domMatch['winnerName'] as String?) ?? (dS1 > dS2 ? dT1 : dT2);
      final loser = winner == dT1 ? dT2 : dT1;
      mostDominantVictory = {
        'matchId': domMatch['id'] ?? domMatch['backendId'],
        'stage': domMatch['stage'] as String? ?? 'Match',
        't1': dT1,
        't2': dT2,
        'winner': winner,
        'loser': loser,
        't1Score': dS1,
        't2Score': dS2,
        'margin': maxMargin,
        'scoreDisplay': '$dS1 - $dS2',
        'summary': '+$maxMargin $scoreUnit Margin',
        'description': '$winner routed $loser in the most commanding blowout (+${maxMargin} $scoreUnit).',
      };
    }

    // -------------------------------------------------------------
    // Team Performance & Standings
    // -------------------------------------------------------------
    final Map<String, Map<String, dynamic>> teamStatsMap = {};

    for (final t in approvedTeams) {
      final name = t['teamName'] as String? ?? 'Team';
      teamStatsMap[name] = {
        'teamName': name,
        'teamTag': t['teamTag'] as String? ?? _makeTag(name),
        'jerseyColor': t['jerseyColor'] as String? ?? 'Neon Green',
        'captainName': t['captainName'] as String? ?? '',
        'matchesPlayed': 0,
        'wins': 0,
        'losses': 0,
        'draws': 0,
        'goalsFor': 0,
        'goalsAgainst': 0,
        'goalDifference': 0,
        'winPercentage': 0.0,
        'points': 0,
        'streak': 0,
        'cleanSheets': 0,
        'history': <String>[],
      };
    }

    for (final m in completedMatches) {
      final t1 = m['t1'] as String? ?? 'Team 1';
      final t2 = m['t2'] as String? ?? 'Team 2';
      final s1 = (m['t1Score'] as num?)?.toInt() ?? 0;
      final s2 = (m['t2Score'] as num?)?.toInt() ?? 0;
      final winner = m['winnerName'] as String?;

      for (final tName in [t1, t2]) {
        if (!teamStatsMap.containsKey(tName)) {
          teamStatsMap[tName] = {
            'teamName': tName,
            'teamTag': _makeTag(tName),
            'jerseyColor': 'Neon Green',
            'captainName': '',
            'matchesPlayed': 0,
            'wins': 0,
            'losses': 0,
            'draws': 0,
            'goalsFor': 0,
            'goalsAgainst': 0,
            'goalDifference': 0,
            'winPercentage': 0.0,
            'points': 0,
            'streak': 0,
            'cleanSheets': 0,
            'history': <String>[],
          };
        }
      }

      final stat1 = teamStatsMap[t1]!;
      final stat2 = teamStatsMap[t2]!;

      stat1['matchesPlayed'] = (stat1['matchesPlayed'] as int) + 1;
      stat1['goalsFor'] = (stat1['goalsFor'] as int) + s1;
      stat1['goalsAgainst'] = (stat1['goalsAgainst'] as int) + s2;
      if (s2 == 0) stat1['cleanSheets'] = (stat1['cleanSheets'] as int) + 1;

      stat2['matchesPlayed'] = (stat2['matchesPlayed'] as int) + 1;
      stat2['goalsFor'] = (stat2['goalsFor'] as int) + s2;
      stat2['goalsAgainst'] = (stat2['goalsAgainst'] as int) + s1;
      if (s1 == 0) stat2['cleanSheets'] = (stat2['cleanSheets'] as int) + 1;

      final history1 = stat1['history'] as List<String>;
      final history2 = stat2['history'] as List<String>;

      if (winner == t1 || (s1 > s2 && winner == null)) {
        stat1['wins'] = (stat1['wins'] as int) + 1;
        stat1['points'] = (stat1['points'] as int) + 3;
        history1.add('W');
        stat2['losses'] = (stat2['losses'] as int) + 1;
        history2.add('L');
      } else if (winner == t2 || (s2 > s1 && winner == null)) {
        stat2['wins'] = (stat2['wins'] as int) + 1;
        stat2['points'] = (stat2['points'] as int) + 3;
        history2.add('W');
        stat1['losses'] = (stat1['losses'] as int) + 1;
        history1.add('L');
      } else {
        stat1['draws'] = (stat1['draws'] as int) + 1;
        stat1['points'] = (stat1['points'] as int) + 1;
        history1.add('D');
        stat2['draws'] = (stat2['draws'] as int) + 1;
        stat2['points'] = (stat2['points'] as int) + 1;
        history2.add('D');
      }
    }

    // Final calculations for team rankings
    final List<Map<String, dynamic>> teamRankings = teamStatsMap.values.map((s) {
      final mp = s['matchesPlayed'] as int;
      final gf = s['goalsFor'] as int;
      final ga = s['goalsAgainst'] as int;
      final w = s['wins'] as int;
      final gd = gf - ga;
      final history = s['history'] as List<String>;

      int streak = 0;
      for (int i = history.length - 1; i >= 0; i--) {
        if (history[i] == 'W') {
          streak++;
        } else {
          break;
        }
      }

      final winRate = mp > 0 ? double.parse(((w / mp) * 100).toStringAsFixed(1)) : 0.0;

      return {
        ...s,
        'goalDifference': gd,
        'winPercentage': winRate,
        'streak': streak,
      };
    }).toList();

    // Sort by Points > Wins > Goal Difference > Goals For
    teamRankings.sort((a, b) {
      final pComp = (b['points'] as int).compareTo(a['points'] as int);
      if (pComp != 0) return pComp;
      final wComp = (b['wins'] as int).compareTo(a['wins'] as int);
      if (wComp != 0) return wComp;
      final gdComp = (b['goalDifference'] as int).compareTo(a['goalDifference'] as int);
      if (gdComp != 0) return gdComp;
      return (b['goalsFor'] as int).compareTo(a['goalsFor'] as int);
    });

    // Team Superlatives
    Map<String, dynamic> teamSuperlatives = {};
    final activeTeams = teamRankings.where((t) => (t['matchesPlayed'] as int) > 0).toList();

    if (activeTeams.isNotEmpty) {
      final bestAttack = activeTeams.reduce((curr, next) =>
          (curr['goalsFor'] as int) >= (next['goalsFor'] as int) ? curr : next);

      final bestDefense = activeTeams.reduce((curr, next) =>
          (curr['goalsAgainst'] as int) <= (next['goalsAgainst'] as int) ? curr : next);

      final mostWins = activeTeams.reduce((curr, next) =>
          (curr['wins'] as int) >= (next['wins'] as int) ? curr : next);

      final bestGd = activeTeams.reduce((curr, next) =>
          (curr['goalDifference'] as int) >= (next['goalDifference'] as int) ? curr : next);

      final longestStreak = activeTeams.reduce((curr, next) =>
          (curr['streak'] as int) >= (next['streak'] as int) ? curr : next);

      final mostConceded = activeTeams.reduce((curr, next) =>
          (curr['goalsAgainst'] as int) >= (next['goalsAgainst'] as int) ? curr : next);

      final double bestAtkAvg = (bestAttack['matchesPlayed'] as int) > 0
          ? (bestAttack['goalsFor'] as int) / (bestAttack['matchesPlayed'] as int)
          : 0.0;

      teamSuperlatives = {
        'bestAttack': {
          'teamName': bestAttack['teamName'],
          'value': '${bestAttack['goalsFor']} $scoreUnit',
          'detail': '${bestAtkAvg.toStringAsFixed(1)} $scoreUnit / match',
        },
        'bestDefense': {
          'teamName': bestDefense['teamName'],
          'value': '${bestDefense['goalsAgainst']} Conceded',
          'detail': '${bestDefense['cleanSheets']} clean sheet(s)',
        },
        'mostWins': {
          'teamName': mostWins['teamName'],
          'value': '${mostWins['wins']} Wins',
          'detail': '${mostWins['winPercentage']}% win rate',
        },
        'bestGoalDifference': {
          'teamName': bestGd['teamName'],
          'value': '${(bestGd['goalDifference'] as int) > 0 ? "+" : ""}${bestGd['goalDifference']} GD',
          'detail': '${bestGd['goalsFor']} scored, ${bestGd['goalsAgainst']} conceded',
        },
        'longestStreak': {
          'teamName': longestStreak['teamName'],
          'value': '${longestStreak['streak']} Games',
          'detail': 'Consecutive victories',
        },
        'mostConceded': {
          'teamName': mostConceded['teamName'],
          'value': '${mostConceded['goalsAgainst']} Conceded',
          'detail': 'Most goals conceded',
        },
      };
    }

    // -------------------------------------------------------------
    // Player Performance & Leaderboards
    // -------------------------------------------------------------
    final Map<String, dynamic> playerLeaderboards = {};

    // 1. Man of the Match / MVP
    final Map<String, Map<String, dynamic>> mvpMap = {};
    for (final m in completedMatches) {
      final mvpName = m['mvpPlayerName'] as String? ?? (m['mvp'] as String?);
      if (mvpName != null && mvpName.trim().isNotEmpty) {
        final cleanName = mvpName.trim();
        String team = m['winnerName'] as String? ?? (m['t1'] as String? ?? '');
        for (final entry in teamRosters.entries) {
          if (entry.value.any((p) => (p['name'] as String? ?? '').trim().toLowerCase() == cleanName.toLowerCase())) {
            team = entry.key;
            break;
          }
        }
        if (!mvpMap.containsKey(cleanName)) {
          mvpMap[cleanName] = {
            'playerName': cleanName,
            'teamName': team,
            'statName': 'MVP / MOTM',
            'statCount': 0,
          };
        }
        mvpMap[cleanName]!['statCount'] = (mvpMap[cleanName]!['statCount'] as int) + 1;
      }
    }

    if (mvpMap.isNotEmpty) {
      final sortedMvps = mvpMap.values.toList()
        ..sort((a, b) => (b['statCount'] as int).compareTo(a['statCount'] as int));
      playerLeaderboards['mvpAwards'] = sortedMvps.asMap().entries.map((entry) {
        final rank = entry.key + 1;
        final d = entry.value;
        final count = d['statCount'] as int;
        return {
          ...d,
          'rank': rank,
          'statValue': '$count MOTM' + (count > 1 ? ' awards' : ' award'),
        };
      }).toList();
    }

    // 2. Clean Sheets (Football/Soccer goalkeepers)
    if (sportLower.contains('football') || sportLower.contains('soccer')) {
      final Map<String, Map<String, dynamic>> gkCleanSheets = {};
      for (final m in completedMatches) {
        final s1 = (m['t1Score'] as num?)?.toInt() ?? 0;
        final s2 = (m['t2Score'] as num?)?.toInt() ?? 0;
        final t1 = m['t1'] as String? ?? '';
        final t2 = m['t2'] as String? ?? '';

        if (s1 == 0 && t2.isNotEmpty) {
          final squad = teamRosters[t2] ?? [];
          final gk = squad.firstWhere(
            (p) {
              final r = (p['role'] as String? ?? '').toLowerCase();
              return r.contains('goalkeeper') || r.contains('gk');
            },
            orElse: () => squad.isNotEmpty ? squad.first : {'name': '$t2 Goalkeeper'},
          );
          final gkName = gk['name'] as String? ?? '$t2 Goalkeeper';
          if (!gkCleanSheets.containsKey(gkName)) {
            gkCleanSheets[gkName] = {
              'playerName': gkName,
              'teamName': t2,
              'statName': 'Clean Sheets',
              'statCount': 0,
              'role': 'Goalkeeper',
            };
          }
          gkCleanSheets[gkName]!['statCount'] = (gkCleanSheets[gkName]!['statCount'] as int) + 1;
        }

        if (s2 == 0 && t1.isNotEmpty) {
          final squad = teamRosters[t1] ?? [];
          final gk = squad.firstWhere(
            (p) {
              final r = (p['role'] as String? ?? '').toLowerCase();
              return r.contains('goalkeeper') || r.contains('gk');
            },
            orElse: () => squad.isNotEmpty ? squad.first : {'name': '$t1 Goalkeeper'},
          );
          final gkName = gk['name'] as String? ?? '$t1 Goalkeeper';
          if (!gkCleanSheets.containsKey(gkName)) {
            gkCleanSheets[gkName] = {
              'playerName': gkName,
              'teamName': t1,
              'statName': 'Clean Sheets',
              'statCount': 0,
              'role': 'Goalkeeper',
            };
          }
          gkCleanSheets[gkName]!['statCount'] = (gkCleanSheets[gkName]!['statCount'] as int) + 1;
        }
      }

      if (gkCleanSheets.isNotEmpty) {
        final sortedGks = gkCleanSheets.values.toList()
          ..sort((a, b) => (b['statCount'] as int).compareTo(a['statCount'] as int));
        playerLeaderboards['cleanSheets'] = sortedGks.asMap().entries.map((entry) {
          final rank = entry.key + 1;
          final d = entry.value;
          final count = d['statCount'] as int;
          return {
            ...d,
            'rank': rank,
            'statValue': '$count Clean Sheet' + (count > 1 ? 's' : ''),
          };
        }).toList();
      }
    }

    // 3. Top Scorers and Assists from events (if recorded)
    final Map<String, Map<String, dynamic>> scorersMap = {};
    final Map<String, Map<String, dynamic>> assistsMap = {};

    for (final m in completedMatches) {
      final events = (m['events'] as List? ?? []);
      for (final e in events) {
        if (e is Map) {
          final pName = e['player_name'] as String? ?? e['playerName'] as String?;
          final eType = (e['event_type'] as String? ?? e['eventType'] as String? ?? '').toLowerCase();
          final val = (e['value'] as num?)?.toInt() ?? 1;
          final team = (e['team_name'] as String? ?? e['teamName'] as String?) ?? (m['t1'] as String? ?? '');

          if (pName != null && pName.isNotEmpty) {
            if (eType.contains('goal') || eType.contains('point') || eType.contains('run') || eType.contains('basket')) {
              if (!scorersMap.containsKey(pName)) {
                scorersMap[pName] = {
                  'playerName': pName,
                  'teamName': team,
                  'statName': 'Top $scoreUnit',
                  'statCount': 0,
                };
              }
              scorersMap[pName]!['statCount'] = (scorersMap[pName]!['statCount'] as int) + val;
            } else if (eType.contains('assist')) {
              if (!assistsMap.containsKey(pName)) {
                assistsMap[pName] = {
                  'playerName': pName,
                  'teamName': team,
                  'statName': 'Assists',
                  'statCount': 0,
                };
              }
              assistsMap[pName]!['statCount'] = (assistsMap[pName]!['statCount'] as int) + val;
            }
          }
        }
      }
    }

    if (scorersMap.isNotEmpty) {
      final sortedScorers = scorersMap.values.toList()
        ..sort((a, b) => (b['statCount'] as int).compareTo(a['statCount'] as int));
      playerLeaderboards['topScorers'] = sortedScorers.asMap().entries.map((entry) {
        final rank = entry.key + 1;
        final d = entry.value;
        final count = d['statCount'] as int;
        return {
          ...d,
          'rank': rank,
          'statValue': '$count $scoreUnit',
        };
      }).toList();
    }

    if (assistsMap.isNotEmpty) {
      final sortedAssists = assistsMap.values.toList()
        ..sort((a, b) => (b['statCount'] as int).compareTo(a['statCount'] as int));
      playerLeaderboards['mostAssists'] = sortedAssists.asMap().entries.map((entry) {
        final rank = entry.key + 1;
        final d = entry.value;
        final count = d['statCount'] as int;
        return {
          ...d,
          'rank': rank,
          'statValue': '$count Assists',
        };
      }).toList();
    }

    // 4. Most Appearances and Most Wins
    final Map<String, Map<String, dynamic>> playerApps = {};
    final Map<String, Map<String, dynamic>> playerWins = {};

    for (final entry in teamRosters.entries) {
      final teamName = entry.key;
      final squad = entry.value;
      final stat = teamStatsMap[teamName];
      if (stat == null) continue;

      final apps = stat['matchesPlayed'] as int;
      final wins = stat['wins'] as int;

      for (final p in squad) {
        final pName = (p['name'] as String? ?? '').trim();
        if (pName.isEmpty) continue;
        final role = p['role'] as String?;
        final jersey = p['jersey'] as String? ?? p['jersey_number'] as String?;

        if (apps > 0) {
          playerApps[pName] = {
            'playerName': pName,
            'teamName': teamName,
            'statName': 'Appearances',
            'statCount': apps,
            'role': role,
            'jersey': jersey,
          };
        }

        if (wins > 0) {
          playerWins[pName] = {
            'playerName': pName,
            'teamName': teamName,
            'statName': 'Match Wins',
            'statCount': wins,
            'role': role,
            'jersey': jersey,
          };
        }
      }
    }

    if (playerApps.isNotEmpty) {
      final sortedApps = playerApps.values.toList()
        ..sort((a, b) => (b['statCount'] as int).compareTo(a['statCount'] as int));
      playerLeaderboards['mostAppearances'] = sortedApps.take(10).toList().asMap().entries.map((entry) {
        final rank = entry.key + 1;
        final d = entry.value;
        final count = d['statCount'] as int;
        return {
          ...d,
          'rank': rank,
          'statValue': '$count ' + (count == 1 ? 'Match' : 'Matches'),
        };
      }).toList();
    }

    if (playerWins.isNotEmpty) {
      final sortedWins = playerWins.values.toList()
        ..sort((a, b) => (b['statCount'] as int).compareTo(a['statCount'] as int));
      playerLeaderboards['mostWins'] = sortedWins.take(10).toList().asMap().entries.map((entry) {
        final rank = entry.key + 1;
        final d = entry.value;
        final count = d['statCount'] as int;
        return {
          ...d,
          'rank': rank,
          'statValue': '$count ' + (count == 1 ? 'Win' : 'Wins'),
        };
      }).toList();
    }

    // -------------------------------------------------------------
    // Tournament Records & Milestones
    // -------------------------------------------------------------
    final List<Map<String, dynamic>> records = [];
    if (completedMatches.isNotEmpty) {
      if (highestScoringMatch != null) {
        records.add({
          'title': 'Highest Match Aggregate',
          'record': '${highestScoringMatch['totalScore']} $scoreUnit',
          'holder': '${highestScoringMatch['t1']} vs ${highestScoringMatch['t2']}',
          'stage': highestScoringMatch['stage'],
          'icon': 'local_fire_department_rounded',
        });
      }

      if (mostDominantVictory != null) {
        records.add({
          'title': 'Largest Winning Margin',
          'record': '+${mostDominantVictory['margin']} $scoreUnit',
          'holder': mostDominantVictory['winner'],
          'stage': mostDominantVictory['stage'],
          'icon': 'emoji_events_rounded',
        });
      }

      if (teamSuperlatives.containsKey('bestDefense') && activeTeams.isNotEmpty) {
        final bDef = teamSuperlatives['bestDefense'];
        records.add({
          'title': 'Defensive Fortress Record',
          'record': bDef['value'],
          'holder': bDef['teamName'],
          'stage': bDef['detail'],
          'icon': 'shield_rounded',
        });
      }

      if (teamSuperlatives.containsKey('longestStreak')) {
        final strk = teamSuperlatives['longestStreak'];
        if ((strk['value'] as String) != '0 Games') {
          records.add({
            'title': 'Longest Winning Streak',
            'record': strk['value'],
            'holder': strk['teamName'],
            'stage': 'Tournament Run',
            'icon': 'bolt_rounded',
          });
        }
      }
    }

    return {
      'sport': sport,
      'format': format,
      'status': status,
      'scoreUnit': scoreUnit,
      'scoreUnitSingular': scoreUnitSingular,
      'general': generalStats,
      'highlights': {
        'highestScoringMatch': highestScoringMatch,
        'closestMatch': closestMatch,
        'mostDominantVictory': mostDominantVictory,
      },
      'teamRankings': teamRankings,
      'teamSuperlatives': teamSuperlatives,
      'playerLeaderboards': playerLeaderboards,
      'records': records,
      'hasCompletedMatches': completedMatches.isNotEmpty,
    };
  }

  static String _getScoreUnit(String sportLower) {
    if (sportLower.contains('cricket')) return 'Runs';
    if (sportLower.contains('basketball') || sportLower.contains('volleyball')) return 'Points';
    if (sportLower.contains('badminton') || sportLower.contains('tennis')) return 'Points';
    return 'Goals';
  }

  static String _getScoreUnitSingular(String sportLower) {
    if (sportLower.contains('cricket')) return 'Run';
    if (sportLower.contains('basketball') || sportLower.contains('volleyball')) return 'Point';
    if (sportLower.contains('badminton') || sportLower.contains('tennis')) return 'Point';
    return 'Goal';
  }

  static String _makeTag(String name) {
    final words = name.trim().split(RegExp(r'\s+'));
    if (words.length >= 2) {
      return (words[0][0] + words[1][0]).toUpperCase();
    }
    return name.length >= 3 ? name.substring(0, 3).toUpperCase() : name.toUpperCase();
  }
}
