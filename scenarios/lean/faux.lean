theorem somme_fausse : (List.range 11).foldl (· + ·) 0 = 54 := by
  decide
