theorem somme_dix : (List.range 11).foldl (· + ·) 0 = 55 := by
  decide
